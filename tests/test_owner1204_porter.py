"""오너 12-04 별건 — 포터 「5월 정가(멀티샵)」 역산 원가(판매가 ÷ 9.5×1.10)는 1.44~1.50배 부풀었다 → 원가로 안 씀(원가 의심 · 판정에서 뺌)."""


def _idx(*entries):
    return {"ch:1": {e["src"]: e for e in entries}}


def test_reverse_calculated_cost_is_not_used_and_says_why():
    from src.services import relist_ledger as RL
    rev = {"src": "포터 5월 정가(멀티샵)", "channel_no": "1", "cost": 94641.0, "currency": "JPY",
           "via": "멀티샵 판매가 989000원 ÷ (9.5×1.10) 역산(5월 정가)", "url": "https://www.yoshidakaban.com/x"}
    best = RL.find(_idx(rev), {"channel_no": "1"})
    assert best.get("cost") is None and "원가 의심" in best["cost_doubt"] and best["url"].startswith("https://")
    # 운영 장부는 via가 안 실린다(12-04 실측) — 출처 「포터 5월 정가(멀티샵)」 자체가 의심
    bare = {"src": "포터 5월 정가(멀티샵)", "channel_no": "1", "cost": 103885.0, "currency": "JPY", "code": "PT-622-15152"}
    b0 = RL.find(_idx(bare), {"channel_no": "1"})
    assert b0.get("cost") is None and "포터 5월 정가" in b0["cost_doubt"]
    ok = {"src": "볼트 소싱맵", "channel_no": "1", "cost": 13200.0, "currency": "JPY", "code": "PT-386-91454"}
    assert RL.find(_idx(ok), {"channel_no": "1"})["cost"] == 13200.0            # 다른 출처 포터 정가는 그대로
    live = {"src": "소싱처 실측", "channel_no": "1", "cost": 64900.0, "currency": "JPY"}
    b2 = RL.find({"ch:1": {"a": rev, "b": live}}, {"channel_no": "1"})
    assert b2["cost"] == 64900.0 and "cost_doubt" not in b2                     # 다른 장부의 진짜 원가가 있으면 그걸 씀


def test_judge_marks_doubt_and_leaves_no_margin():
    from src.services import smartstore_relist as SR
    out = SR._margin({"sale_price": 989000}, None, False, {"cost_doubt": "원가 의심 — 판매가에서 거꾸로 계산한 원가(…) · 판정에서 뺌"})
    assert out["cost"] is None and out["margin"] is None and "원가 의심" in out["cost_note"]


def test_is_reverse_cost_words():
    from src.services import relist_ledger as RL
    assert RL.is_reverse_cost({"via": "멀티샵 판매가 1원 ÷ (9.5×1.10) 역산"}) and RL.is_reverse_cost({"via": "판매가에서 거꾸로"})
    assert not RL.is_reverse_cost({"via": "6월 CSV(5월 정가)"}) and not RL.is_reverse_cost({})
    assert RL.is_reverse_cost({"src": "포터 5월 정가(멀티샵)"}) and not RL.is_reverse_cost({"src": "볼트 소싱맵"})


def test_official_list_price_replaces_reverse_cost():
    from src.services import relist_ledger as RL
    assert RL.SRC_KO["porter_official"] == "포터 정가(공식몰 税込)" and RL.SRC_KO["porter_galleria"] == "포터 정가(갤러리아몰 税込)"
    rev = {"src": "포터 5월 정가(멀티샵)", "channel_no": "1", "cost": 94641.0, "currency": "JPY", "code": "PT-994-25002"}
    off = {"src": "포터 정가(공식몰 税込)", "channel_no": "1", "cost": 64900.0, "currency": "JPY", "code": "PT-994-25002"}
    b = RL.find({"ch:1": {"a": rev, "b": off}}, {"channel_no": "1"})
    assert b["cost"] == 64900.0 and b["src"] == "포터 정가(공식몰 税込)" and "cost_doubt" not in b
    assert not RL.is_reverse_cost(off)
