"""tests/test_market_fee_lookup.py — 수수료율을 찾는 곳은 하나이고, 그곳은 짐작하지 않는다.

두 가지를 지킨다.

1. **살아 있는 마켓은 그대로다.** 쿠팡·스마트스토어·11번가·Shopify·WooCommerce의 수수료율은
   `src/markets/fees.py`로 옮기기 전과 같은 숫자다. 옛 식을 이 파일에 다시 세워 환경변수 조합마다 견준다.
2. **모르는 마켓은 보류다.** 지마켓·옥션·톡스토어를 비롯해 수수료율이 정해지지 않은 마켓은
   다른 마켓의 수수료율로 계산하지 않는다 — 등록은 멈추고, 미리보기는 숫자 대신 「수수료율 미정」을 말한다.
"""
from __future__ import annotations

import itertools
import os
from decimal import Decimal

import pytest
from flask import Flask

from src import price
from src.db import settings_pg
from src.markets import fees, registry
from src.pricing import policy

WEB_UI = __import__("src.dashboard.web_ui", fromlist=["web_ui_bp"])

#: 지금 등록이 도는 마켓과 그 별칭(화면·저장·옛 코드가 쓰는 이름 전부).
LIVE_CODES = (
    "coupang", "smartstore", "naver", "naver_commerce", "11st", "elevenst", "eleven",
    "shopify", "woocommerce", "woo", "wc", "kohganemultishop",
    "Coupang", " smartstore ", "coupang:acct-a", "smartstore:acct-b", "shopify:acct-c",
)
#: 수수료율이 정해지지 않은 마켓 — 새로 붙일 마켓과 아무 이름.
UNKNOWN_CODES = ("gmarket", "auction", "talkstore", "lotteon", "no-such-market", "gmarket:acct", "")

POLICY_ENVS = ("PRICING_FEE_COUPANG", "PRICING_FEE_SMARTSTORE", "PRICING_FEE_11ST", "PRICING_FEE_GMARKET")
POLICY_ENV_VALUES = (None, "0.07", "0.0585", "abc", "")
COMMISSION_ENV_VALUES = (None, "7.25", "0", "abc", "100", "-1", "", "  12.5  ")


@pytest.fixture(autouse=True)
def _clean_fee_env(monkeypatch):
    for name in list(os.environ):
        if name.startswith(("PRICING_FEE_", fees.COMMISSION_ENV_HEAD)):
            monkeypatch.delenv(name)


def _set(monkeypatch, name, value):
    if value is None:
        monkeypatch.delenv(name, raising=False)
    else:
        monkeypatch.setenv(name, value)


# ── 옛 식(옮기기 전 코드를 그대로 다시 세운 것) ──────────────────────────────

def _old_env_float(name, default):
    try:
        return float(os.getenv(name, default))
    except Exception:
        return float(default)


def _old_default_table():
    rows = {"coupang": ("PRICING_FEE_COUPANG", 0.108), "smartstore": ("PRICING_FEE_SMARTSTORE", 0.0585),
            "11st": ("PRICING_FEE_11ST", 0.12), "gmarket": ("PRICING_FEE_GMARKET", 0.12)}
    return {k: float(Decimal(str(_old_env_float(env, d))) * 100) for k, (env, d) in rows.items()}


def _old_market_fee_pct(table, market):
    m = (market or "").strip().lower()
    if m in table:
        return float(table[m])
    return float(table.get("coupang", _old_default_table()["coupang"]))


def _old_commission_pct(market):
    aliases = {"11st": "elevenst", "naver": "smartstore", "naver_commerce": "smartstore",
               "kohganemultishop": "woocommerce", "woo": "woocommerce"}
    key = str(market or "").strip().lower()
    key = aliases.get(key, key)
    if not key:
        return None, "마켓을 알 수 없어 판매수수료를 적용하지 못했습니다"
    env = os.getenv(f"MARKET_COMMISSION_PCT_{key.upper()}")
    if env is not None and str(env).strip() != "":
        try:
            pct = Decimal(str(env).strip())
            if not pct.is_finite() or not 0 <= pct < 100:
                return None, "판매수수료율은 0% 이상 100% 미만이어야 합니다"
            return pct, ""
        except Exception:
            return None, f"MARKET_COMMISSION_PCT_{key.upper()} 값을 숫자로 읽지 못했습니다: {env!r}"
    if key == "coupang":
        return Decimal("10.8"), ""
    return None, (f"{key} 판매수수료율이 없습니다 — 실측값을 "
                  f"MARKET_COMMISSION_PCT_{key.upper()}에 넣어 주세요"
                  " (짐작한 수수료로 가격을 매기지 않습니다)")


# ── 1. 살아 있는 마켓: 옛 값 == 새 값 ────────────────────────────────────────

def test_policy_rate_of_live_markets_is_unchanged_for_every_env_combination(monkeypatch):
    """정책 수수료 표와 그 표에서 읽는 마켓 수수료율 — 환경변수 조합 전부(5^4)에서 옮기기 전과 같다."""
    checked = 0
    for combo in itertools.product(POLICY_ENV_VALUES, repeat=len(POLICY_ENVS)):
        for name, value in zip(POLICY_ENVS, combo):
            _set(monkeypatch, name, value)
        old_table = _old_default_table()
        new_table = policy.default_policy()["fees"]["market_pct"]
        for row in ("coupang", "smartstore", "11st"):
            assert new_table[row] == old_table[row], (combo, row)
        merged = policy.merge_policy(None)
        for code in LIVE_CODES:
            assert policy.market_fee_pct(merged, code) == _old_market_fee_pct(old_table, code), (combo, code)
            checked += 1
    assert checked == len(POLICY_ENV_VALUES) ** len(POLICY_ENVS) * len(LIVE_CODES)


@pytest.mark.parametrize("stored", [
    {},
    {"coupang": 11.0},
    {"coupang": 9.5, "smartstore": 4.0, "11st": 13.0},
    {"shopify": 2.9, "woocommerce": 3.0},
    {"elevenst": 12.5},
    {"gmarket": 12.0},
])
def test_policy_rate_of_live_markets_is_unchanged_with_a_saved_policy(stored):
    """셀러가 저장한 정책 표가 있어도 같다(저장한 줄이 이기고, 줄이 없으면 옛 동작 그대로)."""
    merged = policy.merge_policy({"fees": {"market_pct": stored}} if stored else None)
    old_table = {**_old_default_table(), **stored}
    for code in LIVE_CODES:
        assert policy.market_fee_pct(merged, code) == _old_market_fee_pct(old_table, code), (stored, code)
    # 합치지 않은(부분) 정책을 그대로 넘겨도 살아 있는 마켓은 옛 값이다.
    for code in LIVE_CODES:
        assert (policy.market_fee_pct({"fees": {"market_pct": stored}}, code)
                == _old_market_fee_pct(stored, code)), (stored, code)


def test_commission_of_live_markets_is_unchanged_for_every_env_value(monkeypatch):
    """등록 관문이 읽는 판매수수료율 — 마켓마다 환경변수 값 전부에서 옮기기 전과 같다(사유 문장까지)."""
    env_names = sorted({fees.commission_env(code.split(":")[0]) for code in LIVE_CODES})
    for name in env_names:
        for value in COMMISSION_ENV_VALUES:
            _set(monkeypatch, name, value)
            for code in LIVE_CODES + UNKNOWN_CODES:
                assert price.commission_pct(code) == _old_commission_pct(code), (name, value, code)
                assert fees.commission(code) == _old_commission_pct(code), (name, value, code)
        _set(monkeypatch, name, None)


def test_registration_terms_of_live_markets_are_unchanged(monkeypatch):
    """등록에 쓰는 총 공제율(판매수수료·정책 줄·결제·광고) — 살아 있는 마켓은 옛 표로 계산한 값과 같다."""
    for combo in itertools.product((None, "0.07", "0.2"), repeat=3):
        for name, value in zip(POLICY_ENVS[:3], combo):
            _set(monkeypatch, name, value)
        old_table = _old_default_table()
        merged = policy.merge_policy(None)
        for market in ("coupang", "smartstore", "elevenst", "shopify", "woocommerce", "11st", "naver"):
            for commission in (Decimal("0"), Decimal("7.25"), Decimal("10.8"), Decimal("15")):
                key = {"elevenst": "11st", "naver": "smartstore"}.get(market, market)
                expected = (max(commission, Decimal(str(old_table.get(key, commission))))
                            + Decimal(str(merged["fees"]["card_pct"]))
                            + Decimal(str(merged["margin"]["ad_budget_pct"])))
                total, _least = policy.registration_terms(merged, market, commission)
                assert total == expected, (combo, market, commission)


# ── 2. 모르는 마켓: 숫자를 내지 않는다 ───────────────────────────────────────

@pytest.mark.parametrize("market", UNKNOWN_CODES)
def test_unknown_market_has_no_rate_anywhere(market):
    pct, why = fees.commission(market)
    assert pct is None and why
    assert fees.policy_pct(policy.default_policy()["fees"]["market_pct"], market) is None
    with pytest.raises(fees.FeeRateUnknown):
        policy.market_fee_pct(policy.default_policy(), market)


@pytest.mark.parametrize("market", UNKNOWN_CODES)
def test_unknown_market_never_borrows_another_markets_rate(market, monkeypatch):
    """다른 마켓 값을 아무리 넣어도 모르는 마켓은 여전히 모른다."""
    for name, value in (("PRICING_FEE_COUPANG", "0.2"), ("PRICING_FEE_SMARTSTORE", "0.2"),
                        ("PRICING_FEE_11ST", "0.2"), ("MARKET_COMMISSION_PCT_COUPANG", "20"),
                        ("MARKET_COMMISSION_PCT_SMARTSTORE", "20"), ("MARKET_COMMISSION_PCT_ELEVENST", "20")):
        monkeypatch.setenv(name, value)
    assert fees.commission(market)[0] is None
    assert fees.policy_pct(policy.default_policy()["fees"]["market_pct"], market) is None


def test_no_fee_number_is_invented_for_new_markets():
    """기본값이 있는 줄은 지금 등록이 도는 마켓뿐이다. 새 마켓 줄은 값이 들어와야 생긴다."""
    with_default = {row for row, (_env, default) in fees.POLICY_ROWS.items() if default is not None}
    assert with_default == {"coupang", "smartstore", "11st"}
    assert set(fees.policy_table_from_env()) == with_default
    assert set(fees.MEASURED_COMMISSION_PCT) == {"coupang"}
    for code in ("gmarket", "auction", "talkstore"):
        assert code not in fees.LIVE_POLICY_CODES


def test_only_running_markets_keep_the_old_policy_row():
    """쿠팡 줄로 계산해 온 옛 동작은 지금 등록이 도는 마켓 코드에만 남는다 — 심사·수동 마켓은 들어오지 못한다."""
    for code in fees.LIVE_POLICY_CODES:
        market = registry.get(code)
        if market is None:
            assert code == "kohganemultishop", code            # 가격 모듈만 아는 WooCommerce의 옛 이름
            continue
        assert market.state in (registry.STATE_LIVE, registry.STATE_SOON), code
        assert market.has(registry.CAP_UPLOAD), code
    for market in registry.all_markets():
        if market.state in (registry.STATE_REVIEW, registry.STATE_MANUAL):
            for code in (market.id,) + market.aliases:
                assert code not in fees.LIVE_POLICY_CODES, code


@pytest.mark.parametrize("row,env", [("gmarket", "PRICING_FEE_GMARKET"), ("auction", "PRICING_FEE_AUCTION"),
                                     ("talkstore", "PRICING_FEE_TALKSTORE")])
def test_new_market_rate_counts_only_when_it_is_actually_set(row, env, monkeypatch):
    for bad in ("", "abc", "-0.1", "1", "1.5", "nan", "inf"):
        monkeypatch.setenv(env, bad)
        assert row not in policy.default_policy()["fees"]["market_pct"], bad
        with pytest.raises(fees.FeeRateUnknown):
            policy.market_fee_pct(policy.default_policy(), row)
    monkeypatch.setenv(env, "0.09")
    assert policy.default_policy()["fees"]["market_pct"][row] == pytest.approx(9.0)
    assert policy.market_fee_pct(policy.default_policy(), row) == pytest.approx(9.0)
    for other in ("gmarket", "auction", "talkstore"):
        if other != row:
            assert fees.policy_pct(policy.default_policy()["fees"]["market_pct"], other) is None


def test_new_market_uses_its_own_commission_once_it_is_set(monkeypatch):
    monkeypatch.setenv("MARKET_COMMISSION_PCT_GMARKET", "9.9")
    assert fees.commission("gmarket") == (Decimal("9.9"), "")
    assert policy.market_fee_pct(policy.default_policy(), "gmarket") == pytest.approx(9.9)
    assert fees.commission("auction")[0] is None, "지마켓 값이 옥션으로 번지면 안 된다"
    with pytest.raises(fees.FeeRateUnknown):
        policy.market_fee_pct(policy.default_policy(), "auction")


# ── 등록 관문 ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("market", ["gmarket", "auction", "talkstore", "no-such-market"])
def test_loss_gate_holds_a_market_with_no_fee_rate(market, monkeypatch):
    """수수료율을 모르는 마켓은 판매가 관문에서 멈춘다 — 다른 마켓 값이 넉넉히 들어 있어도."""
    from src.seller_console.upload_dispatcher import UploadDispatcher

    monkeypatch.setenv("MARKET_COMMISSION_PCT_COUPANG", "10.8")
    monkeypatch.setenv("MARKET_COMMISSION_PCT_SMARTSTORE", "5.5")
    payload = {"title": "t", "currency": "USD", "price_original": 10.0, "sell_price_krw": 990000}
    held = UploadDispatcher._price_gate(payload, market)
    assert held is not None and held.success is False
    assert held.error_code == "commission_unknown"
    assert "수수료율" in held.message and held.hint


def test_price_suggestion_is_held_for_a_market_with_no_fee_rate():
    from src.pricing import calculator

    for market in ("gmarket", "auction", "talkstore"):
        with pytest.raises(ValueError):
            calculator.calculate_listing_price(
                source_price=25.0, source_currency="USD", weight_kg=0.4, market=market, category="의류")


# ── 가격 미리보기(시뮬레이터) ────────────────────────────────────────────────

def test_simulator_says_fee_unknown_instead_of_a_number():
    for market, label in (("gmarket", "지마켓"), ("auction", "옥션"), ("talkstore", "톡스토어")):
        out = policy.compute_sell_price(None, source_price=25.0, fx_rate=1400.0, market=market, country="US")
        assert out["ok"] is False and out["fee_unknown"] is True
        assert out["sell_price"] is None and out["steps"] == []
        assert fees.UNKNOWN_LABEL in out["reason"] and label in out["reason"]
    known = policy.compute_sell_price(None, source_price=25.0, fx_rate=1400.0, market="coupang", country="US")
    assert known["ok"] is True and known["sell_price"] > 0 and "fee_unknown" not in known


@pytest.fixture()
def client(monkeypatch):
    app = Flask(__name__)
    app.secret_key = "test"
    app.register_blueprint(WEB_UI.web_ui_bp, url_prefix="/dashboard")
    monkeypatch.setattr(WEB_UI, "_get_fx_rates", lambda: {"USDKRW": 1400.0})      # 환율 조회는 밖으로 나가지 않는다
    settings_pg._reset_for_tests()
    c = app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = "seller-1"
        s["user_role"] = "admin"
        s["email"] = "seller@example.com"
    return c


def test_policy_screen_shows_blank_and_fee_unknown_for_gmarket(client):
    html = client.get("/dashboard/fx").get_data(as_text=True)
    field = html.split('name="fee_gmarket"', 1)[1].split("</label>", 1)[0]
    assert 'value=""' in field, "지마켓 칸에 지어낸 숫자가 들어 있다"
    assert fees.UNKNOWN_LABEL in field
    coupang = html.split('name="fee_coupang"', 1)[1].split("</label>", 1)[0]
    assert 'value="10.8"' in coupang and fees.UNKNOWN_LABEL not in coupang


def test_policy_preview_answers_fee_unknown_for_gmarket(client):
    form = {"sample_price": "25", "sample_currency": "USD", "sample_rate": "1400",
            "sample_country": "US", "sample_market": "gmarket"}
    data = client.post("/dashboard/fx/policy/preview", data=form).get_json()
    for side in ("before", "after"):
        assert data[side]["ok"] is False and data[side]["sell_price"] is None
        assert fees.UNKNOWN_LABEL in data[side]["reason"]
    # 셀러가 그 마켓 수수료율을 직접 적으면 그 값으로 계산한다(저장된 정책 쪽은 여전히 미정).
    data = client.post("/dashboard/fx/policy/preview", data={**form, "fee_gmarket": "9"}).get_json()
    assert data["after"]["ok"] is True and data["after"]["sell_price"] > 0
    assert data["before"]["ok"] is False
    assert any("9.00%" in str(step["value"]) for step in data["after"]["steps"])
    coupang = client.post("/dashboard/fx/policy/preview", data={**form, "sample_market": "coupang"}).get_json()
    assert coupang["before"]["ok"] is True and coupang["after"]["ok"] is True
