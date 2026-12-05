"""감독 12-05 오후 4 — 이름으로만 이은 줄이 사진 대조에서 다른 상품이면 그 주소의 원가(이름 일치 장부 · 그 주소 실측)를 안 쓴다.
사진까지 맞춘 새 주소가 있으면 그 원가(「이름+사진 일치」)."""
import pytest


@pytest.fixture
def mem(monkeypatch):
    from src.db import image_translate_queue_pg as st
    m = {}
    monkeypatch.setattr(st, "state_get", lambda k: dict(m.get(k) or {}))
    monkeypatch.setattr(st, "state_set", lambda k, v: m.__setitem__(k, dict(v)))
    monkeypatch.setattr(st, "state_update", lambda k, fn: m.__setitem__(k, fn(dict(m.get(k) or {}))) or m[k], raising=False)
    return m


BAD = "https://snowpeak.com/products/lounge-bundle"


def _seed(RL, store):
    def fn(cur):
        idx = {"ch:13894725755": {"볼트 소싱맵(이름으로 찾음)": {"channel_no": "13894725755", "cost": 368.95, "currency": "USD", "url": BAD, "src": "볼트 소싱맵(이름으로 찾음)"},
                          "소싱처 실측": {"channel_no": "13894725755", "cost": 368.95, "currency": "USD", "url": BAD, "src": "소싱처 실측"}}}
        return dict(cur, store=store, rows=idx)
    RL._update(store, fn)


def test_mismatch_drops_cost_from_bad_url_and_marks_doubt(mem):
    from src.services import relist_ledger as RL
    _seed(RL, "chezgoga")
    out = RL.load_photo_check("chezgoga", [{"channel_no": "13894725755", "origin_no": "9", "bad_url": BAD, "dist": 13}])
    assert out == {"ok": True, "store": "chezgoga", "n": 1, "found": 0, "cleared": 0}
    L = RL.find(RL.index("chezgoga"), {"channel_no": "13894725755", "origin_no": "9"})
    assert not L.get("cost") and L["photo_mismatch"] and "사진이 우리 사진과 다름(거리 13)" in L["cost_doubt"]


def test_found_url_with_photo_match_becomes_cost(mem):
    from src.services import relist_ledger as RL
    _seed(RL, "chezgoga")
    RL.load_photo_check("chezgoga", [{"channel_no": "13894725755", "bad_url": BAD, "dist": 13,
                                      "found": {"url": "https://snowpeak.com/products/red-lounge-set", "price": 299.95, "currency": "USD", "dist": 4}}])
    L = RL.find(RL.index("chezgoga"), {"channel_no": "13894725755"})
    assert L["cost"] == 299.95 and L["url"].endswith("red-lounge-set") and RL._base_src(L["src"]) == "이름+사진 일치"
    assert "cost_doubt" not in L


def test_bad_input_rows_are_ignored(mem):
    from src.services import relist_ledger as RL
    assert RL.load_photo_check("chezgoga", [{"channel_no": "abc", "bad_url": BAD}, {"channel_no": "13894725755", "bad_url": "nope"}])["n"] == 0
