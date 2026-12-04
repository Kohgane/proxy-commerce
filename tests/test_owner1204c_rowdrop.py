"""오너 12-04 오후 감독 2 — 목록에서 한 줄 빼기(사유) · 되돌리기 · 원가 90일 넘고 오늘 실측 없으면 「현재가 확인 필요」."""
from datetime import datetime, timedelta, timezone

import pytest


@pytest.fixture(autouse=True)
def _fx_extra_clean():
    """넓힌 환율 표(모듈 메모리)를 시험마다 비움 — 다른 시험 파일로 새지 않게."""
    from src.fx import extra as X
    X._MEM.update(at=0.0, rates={}, fail_at=0.0)
    yield
    X._MEM.update(at=0.0, rates={}, fail_at=0.0)


@pytest.fixture
def state(monkeypatch):
    s = {}
    import src.db.image_translate_queue_pg as st
    monkeypatch.setattr(st, "state_get", lambda k: s.get(k))
    monkeypatch.setattr(st, "state_set", lambda k, v: s.__setitem__(k, v))
    monkeypatch.delattr(st, "state_update", raising=False)
    from src.services import risk_gate as RG
    RG._rej_cache.update(at=0.0, rows=None)
    yield s


def _d(days):
    return (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")


def _build(monkeypatch, cost_days=30):
    from tests.test_owner1126_relist import FakeUp, _env, _size
    from src.services import relist_ledger as RL
    SR = _env(monkeypatch)
    prods = [{"ch": "30000", "origin": "40000", "name": "램프 A", "price": 200000, "reg": "2026-10-10T00:00:00"},
             {"ch": "30001", "origin": "40001", "name": "램프 B", "price": 200000, "reg": "2026-10-11T00:00:00"}]
    up = FakeUp(prods, {"SALE": 400})
    real = up._api_request

    def api(method, path, data=None):
        res = real(method, path, data)
        if path == "/v1/products/search":
            for i, c in enumerate(res["contents"]):
                c["channelProducts"][0]["sellerManagementCode"] = f"CP-1500000000{i}"
        return res
    up._api_request = api
    RL.load_part("chezgoga", 1, 1, "sourcing_map", [{"code": f"CP-1500000000{i}", "cost": "40", "currency": "USD", "updated": _d(cost_days)}
                                                    for i in range(2)])
    return SR, up, _size


def test_row_drop_store_needs_reason_and_round_trips(state):
    from src.services import row_drop as RD
    sc = RD.scope("relist", "chezgoga")
    assert RD.drop(sc, ["1"], "모름")["ok"] is False                     # 사유는 셋 중 하나
    assert RD.drop(sc, ["1", "2"], "soldout", "오너", {"1": "램프"})["dropped"] == 2
    assert RD.ids(sc) == {"1", "2"} and RD.why_line(RD.rows(sc)["1"]) == "오너가 뺌 — 품절 의심"
    assert [r["no"] for r in RD.listing(sc)] and RD.listing(sc)[0]["why_ko"] == "품절 의심"
    assert RD.undrop(sc, ["1"])["back"] == 1 and RD.ids(sc) == {"2"}
    with pytest.raises(ValueError):
        RD.scope("nope", "x")


def test_relist_drop_takes_row_off_on_list_survives_rebuild_and_only_undo_brings_it_back(state, monkeypatch):
    SR, up, size = _build(monkeypatch)
    p = SR.build("chezgoga", up=up, size_of=size)
    assert {x["channel_no"] for x in p["rows"] if x["action"] == "on"} == {"30000", "30001"}
    out = SR.owner_drop("chezgoga", ["30000"], "soldout", by="오너")
    assert out["ok"] and out["on"] == 1
    row = next(x for x in SR.plan("chezgoga")["rows"] if x["channel_no"] == "30000")
    assert row["action"] == "skip" and row["exclude"][0] == "owner_drop" and row["exclude_detail"][0] == "오너가 뺌 — 품절 의심"
    # 「켤 목록으로」로는 못 돌린다(잠금) — 되돌리기로만
    assert SR.owner_pick("chezgoga", ["30000"])["locked"][0]["why"] == "오너가 뺌"
    p2 = SR.build("chezgoga", up=up, size_of=size)                       # 목록을 새로 만들어도 빠진 채
    assert next(x for x in p2["rows"] if x["channel_no"] == "30000")["action"] == "skip"
    assert SR.owner_undrop("chezgoga", ["30000"])["ok"]
    p3 = SR.build("chezgoga", up=up, size_of=size)
    assert next(x for x in p3["rows"] if x["channel_no"] == "30000")["action"] == "on"


def test_cost_older_than_90_days_without_live_measure_is_not_turned_on(state, monkeypatch):
    SR, up, size = _build(monkeypatch, cost_days=95)                     # 12-04 오후: DAIWA(08-31 원가) 꼴
    p = SR.build("chezgoga", up=up, size_of=size)
    for x in p["rows"]:
        assert x["action"] == "skip" and "cost_stale" in x["exclude"], x["exclude"]
        d = x["exclude_detail"][x["exclude"].index("cost_stale")]
        assert "95일 전" in d and "오늘 실측 없음" in d
    assert SR.REASON_KO["cost_stale"].startswith("현재가 확인 필요")


def test_live_measured_cost_is_never_stale(state, monkeypatch):
    from src.services import relist_ledger as RL
    SR, up, size = _build(monkeypatch, cost_days=200)
    RL.load_part("chezgoga", 1, 1, "source_live", [{"code": "CP-15000000001", "cost": "40", "currency": "USD", "updated": _d(0), "src_state": "ok"}])
    p = SR.build("chezgoga", up=up, size_of=size)
    by = {x["channel_no"]: x for x in p["rows"]}
    assert by["30001"]["action"] == "on" and "cost_stale" not in by["30001"]["exclude"]
    assert "cost_stale" in by["30000"]["exclude"]


def test_price_relist_candidates_skip_dropped_rows(state, monkeypatch):
    from src.services import ss_price_relist as PR, row_drop as RD
    rows = [{"channel_no": c, "origin_no": "o" + c, "name": c, "cost_live": True, "exclude": ["margin_low"], "fit_price": 110, "fit_pct": 5.0,
             "sale_price": 100, "tier": 4} for c in ("1", "2")]
    plan = {"rows": rows, "room": 10, "on": 0, "at": "x"}
    assert PR.candidates("chezgoga", plan=plan)["n"] == 2
    RD.drop(RD.scope("price", "chezgoga"), ["2"], "cost")
    c = PR.candidates("chezgoga", plan=plan)
    assert [x["channel_no"] for x in c["rows"]] == ["1"] and c["dropped"][0]["no"] == "2" and c["dropped"][0]["why_ko"] == "원가 의심"


def test_rereg_drop_changes_verdict_and_undo_restores(state):
    from src.services import ss_reregister as RR
    state[RR.PLAN_KEY.format("chezgoga")] = {"ok": True, "rows": [
        {"channel_no": "1", "verdict": "다시 등록 후보", "to_id": "5000", "name": "a"},
        {"channel_no": "2", "verdict": "다시 등록 후보", "to_id": "5000", "name": "b"}], "candidates": 2}
    out = RR.drop("chezgoga", ["1"], "plain", "오너")
    assert out["ok"] and out["candidates"] == 1
    r = RR.plan("chezgoga")["rows"][0]
    assert r["verdict"] == "오너가 뺌" and r["drop_why"] == "오너가 뺌 — 그냥"
    assert RR.undrop("chezgoga", ["1"])["candidates"] == 2


def test_coupang_targets_and_auto_skip_dropped_vids(state):
    from src.services import cp_sale_fix as CP
    state[CP.PLAN_KEY.format("gogane")] = {"rows": [
        {"vid": "11", "sid": "1", "name": "A", "sale": 100, "fit": 101, "pct": 1.0, "src": True},
        {"vid": "12", "sid": "2", "name": "B", "sale": 100, "fit": 102, "pct": 2.0, "src": True}], "at": "x"}
    assert [x["vid"] for x in CP.targets("gogane")] == ["11", "12"]
    assert CP.drop("gogane", ["11"], "soldout", "오너")["ok"]
    assert [x["vid"] for x in CP.targets("gogane")] == ["12"]
    assert [x["vid"] for x in CP.auto_targets("gogane")["rows"]] == ["12"]
    assert CP.view("gogane")["dropped"][0]["no"] == "11"
    assert CP.undrop("gogane", ["11"])["back"] == 1 and len(CP.targets("gogane")) == 2
    assert CP.drop("nope", ["1"], "plain")["ok"] is False


def test_screens_show_drop_menu_and_undo(state, monkeypatch):
    import os
    os.environ["SELLER_CONSOLE_AUTH"] = "0"
    from src.order_webhook import app
    from src.seller_console import views as V
    from src.services import cp_sale_fix as CP, row_drop as RD
    monkeypatch.setattr(V, "_is_admin_user", lambda: True)
    state[CP.PLAN_KEY.format("gogane")] = {"rows": [{"vid": "11", "sid": "1", "name": "A", "sale": 100, "fit": 101, "pct": 1.0, "src": True}], "at": "x"}
    RD.drop(RD.scope("cp", "gogane"), ["99"], "cost", names={"99": "뺀 상품"})
    c = app.test_client()
    h = c.get("/seller/admin/coupang-sale", headers={"Accept": "text/html"}).get_data(as_text=True)
    assert "이 줄 빼기" in h and "품절 의심" in h and "원가 의심" in h and 'data-role="rd-drop"' in h
    assert "오너가 뺀 줄 1건" in h and 'data-role="rd-undrop"' in h
    r = c.post("/seller/admin/coupang-sale", json={"action": "cp_drop", "acc": "gogane", "vids": ["11"], "why": "plain"})
    assert r.get_json()["ok"] and CP.targets("gogane") == []


def test_extra_fx_only_from_live_sources_and_feeds_landed_cost(state, monkeypatch):
    """12-04 오후 감독 3: 통화 앱 밖(GBP·TWD …) — 실시간 표에서만 · 못 받으면 예전처럼 「지원하지 않는 통화」(지어내지 않음)."""
    from decimal import Decimal
    from src.fx import extra as X
    from src import price as P
    X._MEM.update(at=0.0, rates={}, fail_at=0.0)
    monkeypatch.delenv("FX_USE_LIVE", raising=False)
    monkeypatch.delenv("FX_DISABLE_NETWORK", raising=False)        # 다른 시험이 켜 둔 네트워크 끄기를 물려받지 않게
    monkeypatch.delenv("FX_DISABLE_NETWORK", raising=False)

    def get(url):
        if "frankfurter" in url:
            return {"rates": {"GBP": 0.000556, "SEK": 0.0075}}           # KRW 1원 = 0.000556파운드 → 1파운드 ≈ 1,798.6원
        return {"rates": {"KRW": 1400, "TWD": 32}}                       # TWD는 open.er-api 교차 → 43.75원
    r = X.rates(now=1_000_000.0, get=get)
    assert round(float(r["GBP"]), 1) == 1798.6 and round(float(r["TWD"]), 2) == 43.75 and "SGD" not in r
    assert state[X.KEY]["rates"]["GBP"] and state[X.KEY]["via"].startswith("frankfurter")
    monkeypatch.setattr(X, "rates", lambda **k: {"GBP": Decimal("1800")})
    L = P.landed_cost_krw(Decimal("10"), "GBP", shipping_fee=0, forwarder_fee=0, customs_rate=0)
    assert L == Decimal("18000")
    monkeypatch.setattr(X, "rates", lambda **k: {})
    with pytest.raises(ValueError):                                      # 못 받았으면 예전처럼 환산 안 함
        P.landed_cost_krw(Decimal("10"), "GBP", shipping_fee=0, forwarder_fee=0, customs_rate=0)


def test_extra_fx_failure_backs_off_and_old_table_expires(state, monkeypatch):
    from src.fx import extra as X
    X._MEM.update(at=0.0, rates={}, fail_at=0.0)
    monkeypatch.delenv("FX_USE_LIVE", raising=False)
    monkeypatch.delenv("FX_DISABLE_NETWORK", raising=False)        # 다른 시험이 켜 둔 네트워크 끄기를 물려받지 않게
    calls = []

    def boom(url):
        calls.append(url)
        raise RuntimeError("down")
    assert X.rates(now=5_000_000.0, get=boom) == {} and calls
    n = len(calls)
    assert X.rates(now=5_000_060.0, get=boom) == {} and len(calls) == n            # 30분 안엔 다시 안 물음
    state[X.KEY] = {"rates": {"GBP": "1800"}, "ts": 5_000_000.0 - 4 * 24 * 3600}
    X._MEM.update(at=0.0, rates={}, fail_at=0.0)
    assert X.rates(now=5_000_000.0, get=boom) == {}                                # 3일 넘은 표는 안 씀
    monkeypatch.setenv("FX_USE_LIVE", "0")
    X._MEM.update(at=0.0, rates={}, fail_at=0.0)
    calls.clear()
    assert X.rates(now=6_000_000.0, get=boom) == {} and not calls                   # 시험 스위치면 네트워크 0


def test_apple_start_check_reports_without_values(monkeypatch):
    """12-04 오후 감독 7: 키 없으면 「로그인 화면으로 되돌아감」 · 키 4칸이면 appleid로 302 · client_id 같음(값은 안 실음)."""
    from src.services import diag_export as DX
    for k in ("APPLE_CLIENT_ID", "APPLE_TEAM_ID", "APPLE_KEY_ID", "APPLE_PRIVATE_KEY", "APPLE_CLIENT_SECRET"):
        monkeypatch.delenv(k, raising=False)
    r = DX.apple_start_check()
    assert r["pass"] is False and "되돌아감" in r["why"]
    from src.auth.providers import apple as AP
    monkeypatch.setenv("APPLE_CLIENT_ID", "org.example.web")
    monkeypatch.setattr(AP.AppleProvider, "is_configured", property(lambda self: True), raising=False)
    r = DX.apple_start_check()
    assert r["status"] == 302 and r["to"] == "appleid.apple.com/auth/authorize", r
    assert r["client_id_same"] is True and r["redirect_uri"].endswith("/auth/apple/callback") and r["pass"] is True
    assert "org.example.web" not in str({k: v for k, v in r.items() if k != "redirect_uri"})


def test_ship_dry_one_counts_missing_customs_without_sending():
    """12-04 오후 감독 6: 해외 출고지 맞추기 — 보내지 않고 GET만 · 관부가세 빈 줄이면 채운 몸통(NOT_APPLICABLE — 12-04 밤)."""
    from src.services import ss_ship_switch as SW

    from src.uploaders.naver_uploader import NaverSmartStoreUploader as N

    class Up(N):                                                   # 12-04 밤 4: dry도 실제 _modify_origin(몸통 조립)을 탄다 — GET만 흉내
        def __init__(self):
            self.calls = []

        def _api_request(self, m, path, data=None):
            self.calls.append(m)
            return {"originProduct": {"statusType": "SALE", "deliveryInfo": {"shippingAddressId": 1, "claimDeliveryInfo": {}},
                                      "detailAttribute": {"originAreaInfo": {"originAreaCode": "0200037", "importer": "x"}}}}
    up = Up()
    r = SW.dry_one(up, "123", {"shippingAddressId": 999})
    assert up.calls == ["GET"] and r["changes"] and r["needs_fill"] and r["customs_before"] == "(없음)" and r["customs_after"] == "NOT_APPLICABLE"
    assert r["origin_area"] == "0200037" and r["importer"] is True


def test_daily_auto_line_counts_only_fresh_runs(state):
    """12-04 오후 감독 4 — 어제(30시간 넘은) 회차 숫자를 오늘 것처럼 싣지 않는다 · 아무것도 없으면 줄 없음."""
    from datetime import datetime, timedelta, timezone
    from src.services import cp_sale_fix as CP
    from src.services import ss_sale_margin as SM
    now = datetime(2026, 12, 4, 12, tzinfo=timezone.utc)
    state[CP.AUTO_KEY.format("gogane")] = {"last": {"at": (now - timedelta(hours=11)).isoformat(), "ok": 173, "skip": 5, "fail": 0}}
    state[CP.AUTO_KEY.format("woojoo")] = {"last": {"at": (now - timedelta(hours=40)).isoformat(), "ok": 45, "fail": 4}}
    assert SM.auto_total_line("gocosmos", now=now) == "자동으로 올린 173건(쿠팡 고가네 173 · 우주대행 0 · 스스 0)"
    assert SM.auto_total_line("chezgoga", with_cp=False, now=now) == ""

