"""Z5(오너 2026-10-04, 교체) — 우주대행 묶음 기본 체크 · 한 마켓 보류가 다른 마켓을 막지 않음 · 배송비 비율 보류 + 「그래도 등록」."""
from __future__ import annotations

import json

import pytest
from tests._pv_helper import prevalidate as _pv   # Z9: 사전검증은 202 + 잡(폴링)


@pytest.fixture(autouse=True)
def _y15_owner_ids(monkeypatch):
    """Y15 P0-2(오너 2026-10-23): 오너 서버 자격은 세션 role이 아니라 **user_id 목록**으로 — 이 파일의 「오너 세션 모양」 id를 목록에."""
    monkeypatch.setenv("ADMIN_USER_IDS", "owner-z5-override")


SOFA = {"url": "https://item.taobao.com/item.htm?id=733241700286", "title_src": "格斯潘懒人沙发单人", "title": "격스판 빈백 소파 1인용", "title_ko": "격스판 빈백 소파 1인용",
        "price": "780", "currency": "CNY", "images": ["https://img.alicdn.com/a.jpg", "https://img.alicdn.com/b.jpg"]}
SOFA_DIMS = dict(SOFA, title="격스판 빈백 소파 1인용 90x80x70cm", title_ko="격스판 빈백 소파 1인용 90x80x70cm")   # Y13-C: 실측 있는 소파
LAMP = {"url": "https://detail.tmall.hk/item.htm?id=1", "title_src": "【BLACKHOLES】黑洞小夜灯", "title": "블랙홀 미니 무드등", "title_ko": "블랙홀 미니 무드등",
        "price": "69.9", "currency": "CNY", "images": ["https://img.alicdn.com/a.jpg", "https://img.alicdn.com/b.jpg"]}


@pytest.fixture(autouse=True)
def _fx(monkeypatch):
    from src.seller_console import data_aggregator as D
    monkeypatch.setattr(D, "get_fx_rates", lambda: {"CNY": 188.4, "USD": 1370.5})
    for k in ("SHIPPING_RATIO_HOLD_PCT", "SHIPPING_RATIO_MAX", "SHIPPING_RATE_KRW_PER_KG_CN_DIRECT", "SHIPPING_RATE_KRW_PER_KG_CN_FORWARDER",
              "SHIPPING_RATE_KRW_PER_KG_US", "SHIPPING_VOL_DIVISOR_CN", "SHIPPING_VOL_DIVISOR_US"):
        monkeypatch.delenv(k, raising=False)
    # Z6(2026-10-08) 갱신: 중국발 요율은 배송비 엔진(data/shipping 퍼센티 요율표) — kg당 env는 폐기(무시).
    monkeypatch.delenv("SHIPPING_RATE_KRW_PER_KG_CN", raising=False)
    monkeypatch.delenv("SHIPPING_VOL_DIVISOR", raising=False)
    from src.db import image_translate_queue_pg as st
    st.state_set("ship_settings:shared", {})


def test_sofa_is_held_by_shipping_ratio_and_lamp_passes(monkeypatch):
    """Z6 갱신: 소파(세 변 합 240cm)는 대형화물 → LCL 추정(0.51cbm → 1cbm 94,500원).
    Y13-C(오너 2026-10-18): 가구는 기본 크기로 추정하지 않는다(치수 없으면 「치수 확인 필요」) · 비율 분모 = 판매가 · 기준 `SHIPPING_RATIO_MAX`."""
    from src.seller_console.shipping_ratio import estimate, hold
    from src.seller_console.upload_dispatcher import UploadDispatcher
    s0 = estimate(SOFA)
    assert s0["state"] == "need_dims"
    h0 = [x for x in UploadDispatcher.readiness_holds(dict(SOFA), "coupang") if x["fix"] == "ship_dims"]
    assert h0 and h0[0]["short"] == "치수 확인 필요"
    s = estimate(SOFA_DIMS)
    assert s["state"] == "ok" and s["code"] == "bulky_carrier" and "읽은 치수" in s["basis"]
    assert s["ship_krw"] == 94500 and "LCL 견적 0.51cbm(청구 1cbm) → 94,500원" in s["lcl_line"]
    assert s["sell_krw"] > s["cost_krw"] and s["ratio_pct"] == round(94500 / s["sell_krw"] * 100)
    assert s["line"].startswith(f"운임 94,500원 · 판매가 {s['sell_krw']:,}원 대비 {s['ratio_pct']}%")
    monkeypatch.setenv("SHIPPING_RATIO_MAX", str(s["ratio_pct"] - 1))          # 숫자만 바꿔 보류 경로
    h = [x for x in UploadDispatcher.readiness_holds(dict(SOFA_DIMS), "coupang") if x["fix"] == "ship_ratio"]
    assert h and h[0]["short"].startswith("운임 94,500원 · 판매가 대비 ") and h[0]["short"].endswith("(LCL 추정)")
    lamp = estimate(LAMP)
    assert lamp["state"] == "unknown" and lamp["line"].startswith("무게와 크기를 아직 몰라") and "통과" not in lamp["line"]       # 못 잰 건 통과
    assert hold(dict(LAMP)) is None
    assert not [x for x in UploadDispatcher.readiness_holds(dict(LAMP), "coupang") if x["fix"] == "ship_ratio"]


def test_threshold_and_read_dimensions(monkeypatch):
    from src.seller_console.shipping_ratio import estimate, hold
    box = {"url": "https://item.taobao.com/item.htm?id=2", "title": "접이식 수납함 40x30x20cm", "price": "50", "currency": "CNY"}
    e = estimate(box)
    assert e["basis"] == "상품 글·사진에서 읽은 치수" and e["chargeable_kg"] == 4.0 and e["ship_krw"] == 8800   # 표 4kg
    monkeypatch.setenv("SHIPPING_RATIO_MAX", "0")
    assert hold(box)["fix"] == "ship_ratio"                                    # 임계값 env(숫자만)
    monkeypatch.setenv("SHIPPING_RATIO_MAX", "10000")
    assert hold(box) is None
    monkeypatch.delenv("SHIPPING_RATIO_MAX")
    monkeypatch.setenv("SHIPPING_RATIO_HOLD_PCT", "0")                         # 옛 이름도 읽는다(새 이름이 없을 때)
    assert hold(box)["fix"] == "ship_ratio"


def test_size_table_is_remote_json(monkeypatch):
    from src.seller_console import shipping_ratio as S
    from src.db import image_translate_queue_pg as st
    st.reset_for_tests()
    S.save_rules({"size_defaults": [{"label": "무드등", "keywords": ["무드등"], "dims_cm": [10, 10, 10], "weight_kg": 0.3}]})
    try:
        assert "무드등 기본값" in S.estimate(LAMP)["basis"]
        with pytest.raises(ValueError):
            S.save_rules({"size_defaults": [{"label": "x"}]})
    finally:
        S.save_rules(None)


def _client(seller):
    from src.order_webhook import app
    c = app.test_client()
    with c.session_transaction() as s:
        s["user_id"], s["email"] = seller, "cn-user@example.com"
        s["user_role"] = "admin"                       # Z6: 서버 env 키(오너 자격)는 공유 사용자만
    return c


def test_override_button_records_and_releases_hold(monkeypatch):
    for k in ("COUPANG_ACCESS_KEY", "COUPANG_SECRET_KEY", "COUPANG_VENDOR_ID", "COUPANG_VENDOR_USER_ID",
              "COUPANG_RETURN_CENTER_CODE", "COUPANG_OUTBOUND_SHIPPING_PLACE_CODE", "COUPANG_RETURN_ZIP_CODE",
              "COUPANG_RETURN_ADDRESS", "COUPANG_RETURN_CHARGE_NAME", "COUPANG_COMPANY_CONTACT_NUMBER"):
        monkeypatch.setenv(k, "x1")
    from src.seller_console import collect_history_store as S
    seller = "owner-z5-override"
    monkeypatch.setenv("SHIPPING_RATIO_MAX", "5")                              # Y13-C: 판매가 대비 — 숫자만 낮춰 보류 경로
    ex = dict(SOFA_DIMS)
    iid = S.append(source="extension", url="https://item.taobao.com/item.htm?id=733241700286", seller_id=seller,
                   title=SOFA_DIMS["title"], price="780", currency="CNY", extra=ex)
    c = _client(seller)
    d = _pv(c, {"product": dict(SOFA_DIMS), "markets": ["coupang"], "item_id": iid})
    r = d["results"][0]
    assert r["hold"] and "ship_ratio" in r["fixes"] and "판매가 대비" in r["message"]
    o = c.post(f"/seller/collect/{iid}/ship-ratio-override").get_json()
    assert o["ok"] and o["override"]["by"] == "cn-user@example.com" and "LCL 추정" in o["override"]["line"]
    saved = json.loads(S.get(iid, seller_ids={seller})["extra_json"])["ship_ratio_override"]
    assert saved["ratio_pct"] > 5
    d = _pv(c, {"product": dict(SOFA_DIMS), "markets": ["coupang"], "item_id": iid})
    assert "ship_ratio" not in (d["results"][0].get("fixes") or [])            # 같은 화면 상품으로 다시 → 풀림


def test_m5_has_override_button_wiring():
    from pathlib import Path
    h = Path("src/seller_console/templates/_m5_flow.html").read_text(encoding="utf-8")
    assert "indexOf('ship_ratio')" in h and 'data-role="m5-ship-override"' in h and "그래도 등록" in h


def test_default_bundle_is_woojoo(monkeypatch):
    import src.seller_console.views as V
    monkeypatch.setattr(V, "_is_admin_user", lambda: True)
    monkeypatch.setattr(V, "_shared_markets", lambda: True)        # 순찰 57: 공유 판정은 role이 아니라 정체성
    from src.seller_console import market_cred_view as MCV, smartstore_routing as SR
    monkeypatch.setattr(MCV, "coupang_account_choices", lambda: [
        {"code": "coupang:gogane", "account": "gogane", "label": "쿠팡 — 고가네", "ready": True, "missing": []},
        {"code": "coupang:woojoo", "account": "woojoo", "label": "쿠팡 — 우주대행", "ready": True, "missing": []}])
    monkeypatch.setattr(SR, "store_choices", lambda p=None: [
        {"code": "smartstore:chezgoga", "store": "chezgoga", "label": "스마트스토어 — 셰고가", "business": "gogane",
         "ready": True, "approved": True, "assigned": True, "note": "", "limit_text": "셰고가 850/1,000"},
        {"code": "smartstore:gocosmos", "store": "gocosmos", "label": "스마트스토어 — 고코스모스", "business": "woojoo",
         "ready": True, "approved": True, "assigned": False, "note": "", "limit_text": "고코스모스 881/1,000"}])
    # Z5 후속(2026-10-06): 기본 체크는 `market_pick.apply_checks`가 정한다(지난 등록 → 설정 → 묶음) — 묶음 판정만 여기서
    from src.seller_console import market_pick as MP
    from src.db import image_translate_queue_pg as st
    st.reset_for_tests()
    base = [{"code": m, "label": m, "connected": True, "checked": m == "coupang"} for m in ("coupang", "smartstore", "elevenst")]
    rows = V._with_coupang_accounts(base, {})
    MP.apply_checks(rows, "shared")
    by = {m["code"]: m for m in rows}
    assert by["coupang:woojoo"]["checked"] and by["smartstore:gocosmos"]["checked"]          # 우주대행 묶음 둘 다
    assert not by["coupang:gogane"]["checked"] and not by["smartstore:chezgoga"]["checked"]   # 고가네 묶음은 손으로
    monkeypatch.setenv("MARKET_DEFAULT_BUSINESS", "gogane")
    rows = V._with_coupang_accounts(base, {})
    MP.apply_checks(rows, "shared")
    by = {m["code"]: m for m in rows}
    assert by["coupang:gogane"]["checked"] and not by["coupang:woojoo"]["checked"]


def test_full_gocosmos_holds_only_its_line(monkeypatch):
    """고코스모스 1,000 → 그 줄만 「보류: 스토어 한도」, 쿠팡 우주대행은 그대로 등록(전부-아니면-전무 아님)."""
    from src.seller_console import smartstore_routing as SR
    from src.seller_console.upload_dispatcher import UploadDispatcher, UploadResult
    monkeypatch.setattr(SR, "limit_state", lambda st, fetch=None: {"count": 1000, "limit": 1000, "full": True,
                                                                  "text": "고코스모스 1,000/1,000"})
    monkeypatch.setattr(SR, "price_hold", lambda pd: "")
    import src.seller_console.upload_dispatcher as UD
    monkeypatch.setattr(UD, "smartstore_approved", lambda: True)
    sent = []
    orig = UploadDispatcher._dispatch_one

    def one(self, pd, market):
        if market == "coupang":
            sent.append(market)
            return UploadResult(market=market, success=True, message="등록됨 16400000001")
        return orig(self, pd, market)
    monkeypatch.setattr(UploadDispatcher, "_dispatch_one", one)
    res = UploadDispatcher().dispatch(dict(LAMP), ["coupang:woojoo", "smartstore:gocosmos"])
    by = {r.market: r for r in res.results}
    assert by["coupang:woojoo"].success and sent == ["coupang"]
    assert not by["smartstore:gocosmos"].success and "보류: 스토어 한도" in by["smartstore:gocosmos"].message
    assert res.succeeded == 1 and res.failed == 1



def test_rates_by_origin_and_route(monkeypatch, caplog):
    """Z6 갱신: 중국발 = 요율표(데이터). 옛 kg당 env는 무시+경고 로그. 「요율 미설정」은 요율표 파일이 없을 때만. 미국발은 예전 그대로."""
    import logging
    from src.seller_console import shipping_engine as E, shipping_ratio as S
    MID = {"url": "https://item.taobao.com/item.htm?id=5", "title": "수납함 40x30x20cm", "price": "50", "currency": "CNY"}
    monkeypatch.setenv("SHIPPING_RATE_KRW_PER_KG_CN", "99999")
    E._warned.clear()
    with caplog.at_level(logging.WARNING):
        e = S.estimate(dict(MID))
    assert e["ship_krw"] == 8800 and "SHIPPING_RATE_KRW_PER_KG_CN는 폐기" in caplog.text     # 99999는 안 씀
    monkeypatch.setattr(E, "DATA_DIR", E.DATA_DIR.parent / "no_such_dir")
    e = S.estimate(dict(MID))
    assert e["state"] == "unknown" and e["line"].startswith("요율 미설정 — 비율 판정 생략(요율표 파일 없음")
    us = S.estimate({"url": "https://www.amazon.com/dp/B0X", "title": "box 40x30x20cm", "price": "20", "currency": "USD"})
    assert "미국발 18,000원/kg" in us["line"]
    assert S.estimate({"url": "https://zozo.jp/x", "title": "의자 40x30x20cm", "price": "2000", "currency": "JPY"})["line"].startswith("출발국 요율 없음")


def test_account_default_mode_and_product_override(monkeypatch):
    """Z6 갱신: 계정 기본 배송 방식(설정) → 상품별 해운/항공 토글이 이긴다."""
    from src.order_webhook import app
    from src.seller_console import collect_history_store as CH, shipping_ratio as S
    seller = "owner-z5-mode"
    c = app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = seller
    assert "배송 설정" in c.get("/seller/settings/shipping").get_data(as_text=True)
    c.post("/seller/settings/shipping", data={"provider": "percenty", "default_mode": "air", "lcl_threshold_cbm": "0.5"})
    box = {"url": "https://item.taobao.com/item.htm?id=6", "title": "파우치 무게 1.72kg", "price": "35", "currency": "CNY"}
    assert S.estimate(dict(box, seller_id=seller), seller)["ship_krw"] == 7900            # 항공 2kg
    iid = CH.append(source="extension", url=box["url"], seller_id=seller, title="파우치", price="35", currency="CNY", extra=dict(box))
    assert c.post(f"/seller/collect/{iid}/ship-mode", json={"mode": "sea"}).get_json()["ok"]
    h = c.get(f"/seller/m/item/{iid}").get_data(as_text=True)
    assert 'data-role="m5-ship-mode"' in h and 'class="m5-mode-btn is-on" data-mode="sea"' in h
    assert "6,400원" in h                                                              # 해운 2kg
