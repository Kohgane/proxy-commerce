"""tests/test_v45_supabase_stage2.py — 이관 2단계: market_links(연동정보·암호화 컬럼).

data/<seller>.json(Render ephemeral) → PG(영속). 값은 Fernet 암호문(enc_blob)에만.
검증: 저장→재시작→유지 / DB엔 암호문(평문 0) / 셀러 격리 / 삭제.
SUPABASE_DB_URL 설정 시에만 실행(미설정=data/ 파일 폴백, skip).
"""
from __future__ import annotations

import os

import pytest

_PG = os.getenv("SUPABASE_DB_URL") or os.getenv("DATABASE_URL")
pytestmark = pytest.mark.skipif(not _PG, reason="SUPABASE_DB_URL 미설정 — PG 이관 테스트 skip")


@pytest.fixture
def pgclean(monkeypatch):
    from cryptography.fernet import Fernet
    monkeypatch.setenv("MARKET_CRED_ENC_KEY", Fernet.generate_key().decode())
    import src.db.pg as pg
    pg.reset_state()
    assert pg.pg_enabled()
    pg.init_schema()
    with pg.tx() as cur:
        cur.execute("TRUNCATE market_links")
    yield pg
    pg.reset_state()


def test_save_get_persist_across_restart(pgclean):
    from src.seller_console import market_credentials as mc
    mc.save("u1", "coupang", {"COUPANG_ACCESS_KEY": "AK", "COUPANG_SECRET_KEY": "SK", "COUPANG_VENDOR_ID": "A1"})
    assert mc.get("u1", "coupang")["COUPANG_ACCESS_KEY"] == "AK"
    pgclean.reset_state()   # 재시작 시뮬
    got = mc.get("u1", "coupang")
    assert got["COUPANG_SECRET_KEY"] == "SK" and got["COUPANG_VENDOR_ID"] == "A1"


def test_db_stores_ciphertext_not_plaintext(pgclean):
    from src.seller_console import market_credentials as mc
    mc.save("u1", "coupang", {"COUPANG_SECRET_KEY": "TOPSECRET123"})
    with pgclean.query() as cur:
        cur.execute("SELECT enc_blob, is_encrypted FROM market_links WHERE user_id='u1' AND market='coupang'")
        blob, enc = cur.fetchone()
    assert enc is True
    assert "TOPSECRET123" not in blob          # 평문 노출 0
    assert blob.startswith("gAAAA")            # Fernet 암호문


def test_scope_isolation_and_delete(pgclean):
    from src.seller_console import market_credentials as mc
    mc.save("u1", "smartstore", {"NAVER_CLIENT_ID": "cid"})
    assert mc.get("u2", "smartstore") == {}    # 타 셀러 미노출
    assert mc.delete("u1", "smartstore") is True
    assert mc.get("u1", "smartstore") == {}


def test_linked_sellers_lists_only_active_links(pgclean):
    from src.seller_console import market_credentials as mc
    mc.save("u1", "coupang", {"COUPANG_ACCESS_KEY": "AK"})
    mc.save("u1", "smartstore", {"NAVER_CLIENT_ID": "cid"})
    mc.save("u2", "shopify", {"SHOPIFY_CLIENT_ID": "x"})
    mc.save("u3", "smartstore", {"NAVER_CLIENT_ID": "cid"})
    mc.delete("u3", "smartstore")
    assert mc.linked_sellers({"coupang": "쿠팡", "smartstore": "스마트스토어"}) == ["u1"]


def test_merge_keeps_existing_fields(pgclean):
    from src.seller_console import market_credentials as mc
    mc.save("u1", "coupang", {"COUPANG_ACCESS_KEY": "AK", "COUPANG_SECRET_KEY": "SK"})
    mc.save("u1", "coupang", {"COUPANG_VENDOR_ID": "V1"})   # 일부만 갱신
    got = mc.get("u1", "coupang")
    assert got["COUPANG_ACCESS_KEY"] == "AK" and got["COUPANG_VENDOR_ID"] == "V1"


# ── 폴백(무-PG) 소스 계약 ───────────────────────────────────────────────────────
def test_fallback_contract_source():
    from pathlib import Path
    src = Path("src/seller_console/market_credentials.py").read_text(encoding="utf-8")
    assert "def _pg_links()" in src
    assert "def load_all_from_file(" in src        # 이관 스크립트용 파일 직접 로더
    assert "_b.save(seller_id, market, merged)" in src
    sch = Path("src/db/schema_stage2.sql").read_text(encoding="utf-8")
    assert "market_links" in sch and "enc_blob" in sch


def test_smartstore_stale_snapshot_cannot_replace_or_disconnect(pgclean):
    from src.db import market_links_pg as links
    key = ("seller", "smartstore")
    old = {"NAVER_CLIENT_ID": "old"}
    new = {"NAVER_CLIENT_ID": "new"}
    assert links.change_if_current(*key, {}, old)
    assert not links.change_if_current(*key, {}, new)
    assert links.change_if_current(*key, old, new)
    assert not links.change_if_current(*key, old, old)
    assert not links.change_if_current(*key, old, None)
    assert links.get(*key) == new
    assert links.change_if_current(*key, new, None)
    assert not links.change_if_current(*key, new, old)
    assert links.get(*key) == {}


@pytest.mark.parametrize("market", ["smartstore", "coupang"])
@pytest.mark.parametrize("disconnect", [False, True])
def test_store_switch_and_sync_pause_commit_together(pgclean, monkeypatch, market, disconnect):
    from src.db import image_translate_queue_pg as state
    from src.seller_console import market_credentials as mc
    from src.seller_console.orders import sync_service as sync

    owner = "switch-test"
    monkeypatch.setattr(mc, "seller_is_shared", lambda sid: False)
    key = sync._sync_key(owner)
    old = {"NAVER_CLIENT_ID": "old", "NAVER_CLIENT_SECRET": "old-secret"}
    new = {"NAVER_CLIENT_ID": "next", "NAVER_CLIENT_SECRET": "next-secret"}
    if market == "coupang":
        old = {"COUPANG_VENDOR_ID": "old", "COUPANG_ACCESS_KEY": "a", "COUPANG_SECRET_KEY": "s",
               "COUPANG_RETURN_CENTER_CODE": "123"}
        new = {"COUPANG_VENDOR_ID": "next", "COUPANG_ACCESS_KEY": "b", "COUPANG_SECRET_KEY": "t"}
    prior = {"auto": True, "active_sync": "in-flight"}
    mc.save(owner, market, old, expected_client_id="")
    state.state_set(key, prior)
    real_stop = sync.stop_auto

    def interrupt(*args, **kwargs):
        real_stop(*args, **kwargs)
        raise RuntimeError("interrupted")

    def change_store():
        if disconnect:
            assert mc.delete(owner, market, expected_client_id="old")
        else:
            mc.save(owner, market, new, expected_client_id="old", replace_store=True)

    with monkeypatch.context() as patch:
        patch.setattr(sync, "stop_auto", interrupt)
        with pytest.raises(RuntimeError, match="interrupted"):
            change_store()
    assert mc.get(owner, market) == old
    assert state.state_get_fresh(key) == prior
    change_store()
    assert mc.get(owner, market) == ({} if disconnect else new)
    assert state.state_get_fresh(key) == {"auto": False, "bad": {}}
