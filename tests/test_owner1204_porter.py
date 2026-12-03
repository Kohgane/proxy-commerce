"""오너 12-04 별건 — 포터 「5월 정가(멀티샵)」 역산 원가(판매가 ÷ 9.5×1.10)는 1.44~1.50배 부풀었다 → 원가로 안 씀(원가 의심 · 판정에서 뺌)."""


def _idx(*entries):
    return {"ch:1": {e["src"]: e for e in entries}}


def test_reverse_calculated_cost_is_not_used_and_says_why():
    from src.services import relist_ledger as RL
    rev = {"src": "포터 5월 정가(멀티샵)", "channel_no": "1", "cost": 94641.0, "currency": "JPY",
           "via": "멀티샵 판매가 989000원 ÷ (9.5×1.10) 역산(5월 정가)", "url": "https://www.yoshidakaban.com/x"}
    best = RL.find(_idx(rev), {"channel_no": "1"})
    assert best.get("cost") is None and "원가 의심" in best["cost_doubt"] and best["url"].startswith("https://")
    ok = {"src": "포터 5월 정가(멀티샵)", "channel_no": "1", "cost": 64900.0, "currency": "JPY", "via": "6월 CSV a.csv(5월 정가)"}
    assert RL.find(_idx(ok), {"channel_no": "1"})["cost"] == 64900.0           # CSV·메타 엔화가는 그대로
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
