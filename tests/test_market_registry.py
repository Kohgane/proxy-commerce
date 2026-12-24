"""마켓 등록부(`src/markets/registry.py`)와 흩어진 마켓 표가 어긋나지 않는지 본다.

새 마켓 = 등록부 한 줄 + 그 마켓이 가진 기능만큼 아래 표에 줄. 한쪽만 고치면 여기서 멈춘다.
(모듈을 불러 값으로 견준다 — 소스 글자를 읽지 않는다.)
"""
from __future__ import annotations

import pytest

from src.markets import registry as reg


# ── 등록부 자체 ──────────────────────────────────────────────────────────────

def test_entries_are_well_formed():
    seen_codes = set()
    for m in reg.all_markets():
        assert m.id == m.id.strip().lower() and m.id, m
        assert ":" not in m.id, "':'는 계정 코드 구분자다"
        assert m.label.strip(), m.id
        assert m.state in reg.STATES, (m.id, m.state)
        assert m.env_prefixes, f"{m.id}: 접두가 없으면 격리가 그 마켓 이름을 가리지 못한다"
        for p in m.env_prefixes:
            assert p == p.upper() and p.endswith("_") and len(p) >= 3, (m.id, p)
        assert m.capabilities <= set(reg.CAPABILITIES), (m.id, m.capabilities)
        for code in (m.id,) + m.aliases:
            assert code not in seen_codes, f"코드가 두 마켓에 걸렸다: {code}"
            seen_codes.add(code)


def test_env_prefixes_do_not_overlap_between_markets():
    """한 접두가 다른 마켓 접두의 머리면 환경변수 이름의 주인이 둘이 된다."""
    owned = [(p, m.id) for m in reg.all_markets() for p in m.env_prefixes]
    for p, owner in owned:
        for q, other in owned:
            if owner != other:
                assert not p.startswith(q), f"{owner}:{p} 가 {other}:{q} 에 먹힌다"


def test_lookup_and_canonical():
    assert reg.canonical("11st") == "elevenst"
    assert reg.canonical(" Naver ") == "smartstore"
    assert reg.canonical("no-such-market") == "no-such-market"      # 모르는 코드는 조용히 바꾸지 않는다
    assert reg.get("coupang:anything").id == "coupang"              # 계정 코드는 앞부분으로
    assert reg.get("no-such-market") is None
    assert not reg.is_registered("")


def test_fee_env_is_the_name_the_loss_gate_reads(monkeypatch):
    """등록부의 수수료 환경변수 이름 = 가격 모듈이 실제로 읽는 이름. 값이 없고 실측도 없으면 보류(None)."""
    from src import price

    for m in reg.all_markets():
        assert m.fee_env == reg.FEE_ENV_HEAD + m.id.upper()
        monkeypatch.setenv(m.fee_env, "7.25")
        pct, why = price.commission_pct(m.id)
        assert str(pct) == "7.25" and why == "", m.id
        monkeypatch.delenv(m.fee_env)
        pct, why = price.commission_pct(m.id)
        if m.id in price.MEASURED_COMMISSION_PCT:
            assert pct == price.MEASURED_COMMISSION_PCT[m.id]
        else:
            assert pct is None and why, f"{m.id}: 수수료를 모르면 보류여야 한다(다른 마켓 값으로 대신하지 않는다)"


def test_price_aliases_point_at_registered_markets():
    from src import price

    for alias, target in price._MARKET_ALIASES.items():
        assert target in reg.ids(), (alias, target)
        if reg.is_registered(alias):
            assert reg.canonical(alias) == target, alias


# ── 자격 저장소 ──────────────────────────────────────────────────────────────

def test_credential_store_reads_the_registry():
    from src.seller_console import market_credentials as mc

    assert mc.MARKET_ALIASES == reg.aliases()
    assert tuple(mc.MARKET_ENV_PREFIXES) == reg.env_prefixes()
    assert set(mc.MARKET_LABELS) == set(mc.SUPPORTED_MARKETS)
    for m in mc.SUPPORTED_MARKETS:
        assert mc.MARKET_LABELS[m] == reg.get(m).label
        assert mc.canonical_market(m) == m
    for alias, target in reg.aliases().items():
        assert mc.canonical_market(alias) == target


def test_credential_fields_match_registry_capability():
    from src.seller_console import market_credentials as mc

    assert set(mc.MARKET_CRED_FIELDS) == set(reg.with_capability(reg.CAP_CREDENTIALS))
    # 화면 순서 = 등록부 순서
    assert list(mc.MARKET_CRED_FIELDS) == [m for m in reg.ids() if m in mc.MARKET_CRED_FIELDS]


def test_every_credential_env_starts_with_its_markets_prefix():
    """연동 칸 이름이 그 마켓 접두로 시작해야 격리가 서버 값을 가린다(아니면 남의 셀러가 서버 값을 읽는다)."""
    from src.seller_console import market_credentials as mc

    for market, fields in mc.MARKET_CRED_FIELDS.items():
        prefixes = reg.get(market).env_prefixes
        for f in fields:
            assert f["env"].startswith(prefixes), (market, f["env"])
            if f["env"] not in mc.SERVER_SETTING_ENVS:
                assert mc._is_market_env(f["env"]), (market, f["env"])


def test_server_setting_and_account_envs_use_registered_prefixes():
    from src.seller_console import market_credentials as mc

    for name in mc.SERVER_SETTING_ENVS:
        assert name.startswith(reg.env_prefixes()), name
    for pfx in mc.COUPANG_ACCOUNT_PREFIX.values():
        assert pfx.startswith(reg.get("coupang").env_prefixes), pfx


def test_esm_client_envs_sit_under_a_registered_prefix():
    """ESM 클라이언트의 스위치 · 비밀 값 이름 — 등록부 접두 안에 있어야 격리가 가린다(오너 서버 값으로 남의 셀러 요청이 나가지 않게)."""
    from src.seller_console import market_credentials as mc
    from src.uploaders import esm_client as esm

    owner = reg.get("gmarket")
    assert "ESM_" in owner.env_prefixes and "ESM_" in reg.env_prefixes()
    for name in (esm.ENABLE_ENV, esm.SECRET_ENV):
        assert name.startswith(owner.env_prefixes), name
        assert mc._is_market_env(name), f"{name}: 격리가 가리지 않는다"
        assert name not in mc.SERVER_SETTING_ENVS, f"{name}: 격리 중에도 보이는 목록에 올리지 않는다"
        assert name not in {f for f, _label in owner.public_fields}, f"{name}: 화면 칸으로 받지 않는다"
    # 연결 확인이 보는 사이트 = 등록부의 직접 등록 마켓 줄
    assert set(esm.SITE_CODES) == {"gmarket", "auction"} and all(reg.hand_market(s) is not None for s in esm.SITE_CODES)


def test_isolation_keeps_hiding_every_prefix_it_hid_before():
    """등록부로 옮기기 전에 가리던 접두 — 하나라도 빠지면 그 이름의 서버 값이 남의 셀러에게 보인다."""
    before = {"COUPANG_", "NAVER_", "SMARTSTORE_", "ELEVENST_", "SHOPIFY_", "WC_", "WOO_", "WOOCOMMERCE_", "SHOPEE_"}
    assert before <= set(reg.env_prefixes())


# ── 업로드 디스패처 ──────────────────────────────────────────────────────────

def test_dispatcher_lists_match_registry_capability():
    from src.seller_console import upload_dispatcher as ud

    upload = set(reg.with_capability(reg.CAP_UPLOAD))
    assert set(ud.SUPPORTED_MARKETS) == upload
    assert len(ud.SUPPORTED_MARKETS) == len(set(ud.SUPPORTED_MARKETS))
    assert set(ud._MARKET_REQUIRED_ENVS) == upload
    assert set(ud._MARKET_TOKEN_HINTS) == upload
    for code in ud.MARKET_LABELS:
        assert reg.get(code) is not None and reg.get(code).has(reg.CAP_UPLOAD), code
    for m in ud.SUPPORTED_MARKETS:
        assert m in ud.MARKET_LABELS, m
    for code in ud.ACCOUNT_MARKET_CODES:
        assert ":" in code and reg.get(code).id in upload, code


def test_dispatcher_required_envs_use_the_markets_prefix():
    from src.seller_console import upload_dispatcher as ud

    for market, names in ud._MARKET_REQUIRED_ENVS.items():
        for name in names:
            assert name.startswith(reg.get(market).env_prefixes), (market, name)


def test_upload_needs_a_connect_form():
    """등록 분기가 있는데 키 넣을 칸이 없는 마켓은 셀러가 쓸 수 없다."""
    for m in reg.all_markets():
        if m.has(reg.CAP_UPLOAD):
            assert m.has(reg.CAP_CREDENTIALS), m.id


# ── 진단 · 홈 · 공개 페이지 ─────────────────────────────────────────────────

def test_diagnostics_table_matches_registry_capability():
    from src.seller_console.market_integration_diagnostics import MARKET_GUIDES, resolve_market_key

    keys = [reg.canonical(k) for k in MARKET_GUIDES]
    assert len(keys) == len(set(keys)), "같은 마켓이 진단 표에 두 이름으로 있다"
    assert set(keys) == set(reg.with_capability(reg.CAP_DIAGNOSTICS))
    for m in reg.with_capability(reg.CAP_DIAGNOSTICS):
        assert reg.canonical(resolve_market_key(m)) == m
    for m in reg.all_markets():
        if not m.has(reg.CAP_DIAGNOSTICS):
            with pytest.raises(KeyError):
                resolve_market_key(m.id)


def test_home_market_rows_are_registered():
    from src.seller_console import home_bundles as hb

    for code, _name in hb.MY_MARKETS:
        assert reg.is_registered(code) and reg.canonical(code) == code, code
    for code, _acct, _market in hb.MARKET_ROWS:
        assert reg.is_registered(code), code


def test_public_page_lists_match_registry_state():
    """공개 페이지가 「연동됨」이라 말하는 곳 = 등록부 live. 그 밖의 이름은 등록부의 live 아닌 마켓이거나 이름만 알리는 곳."""
    from src.public_site import views as pub

    assert set(pub.MARKETS_LIVE) == {m.public_name for m in reg.in_state(reg.STATE_LIVE)}
    not_live = {m.public_name for m in reg.all_markets() if m.state != reg.STATE_LIVE}
    for name in pub.MARKETS_SOON:
        assert name in not_live or name in reg.PUBLIC_ANNOUNCED_ONLY, name
    assert not_live <= set(pub.MARKETS_SOON), "등록부에 있는 live 아닌 마켓이 공개 페이지에서 빠졌다"
    assert set(pub.MARKETS_NEED_API) <= set(pub.MARKETS_SOON)
    assert not set(pub.MARKETS_LIVE) & set(pub.MARKETS_SOON)
    for name in reg.PUBLIC_ANNOUNCED_ONLY:
        assert name not in {m.public_name for m in reg.all_markets()}, f"{name}: 등록부 줄이 생겼으면 목록에서 뺀다"


def test_hand_only_markets_are_honest_about_what_they_cannot_do():
    """자동 등록이 안 되는 마켓(심사 중 · API 없음) — 키 칸 · 등록 분기가 없고, 이유를 적어야 하며, 받는 칸은 비밀이 아니어야 한다."""
    secretish = ("KEY", "SECRET", "TOKEN", "PASSWORD", "PASSWD", "PW")
    for m in reg.all_markets():
        if not m.hand_only:
            assert not m.why and not m.manual_url and not m.public_fields, m.id
            continue
        assert not m.has(reg.CAP_CREDENTIALS) and not m.has(reg.CAP_UPLOAD), m.id
        assert m.why.strip(), f"{m.id}: 왜 자동 등록이 안 되는지 적어야 한다"
        assert not m.manual_url or m.manual_url.startswith("https://"), m.id
        for name, label in m.public_fields:
            assert name == name.upper() and name.startswith(m.env_prefixes) and label.strip(), (m.id, name)
            assert not any(part in secretish for part in name.split("_")), f"{m.id}: {name} — 비밀 값은 이 칸으로 받지 않는다"
    assert reg.hand_market("coupang") is None and reg.hand_market("") is None
    assert all(reg.hand_market(m.id) is m for m in reg.hand_only())
