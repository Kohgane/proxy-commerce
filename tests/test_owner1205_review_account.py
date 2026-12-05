"""감독 12-05 오후 3 — 심사 계정: 5화면 노출 점검 · 한도 Pro · 사파리 공유 서버 흉내."""
from src.services import review_account as RA


def _acc(monkeypatch, ids=("u-review-1",)):
    monkeypatch.setattr(RA, "find_account", lambda email: {"ok": True, "email": "ci…@gmail.com", "ids": list(ids), "via": ["이메일 가입"]})


def test_screens_reports_table(monkeypatch):
    _acc(monkeypatch)
    from src.seller_console import collect_history_store as chs
    monkeypatch.setattr(chs, "list_items", lambda **k: [{"id": "abcdef01", "source": "sample"}])
    r = RA.screens("x@example.com")
    assert [x["screen"] for x in r["rows"]] == ["대시보드", "목록", "주문", "마켓 연동", "더보기"]
    for x in r["rows"]:
        assert set(x) >= {"status", "admin", "owner_names", "items_not_mine", "order_rows"}
    assert r["mine"] == 1


def test_limits_sets_pro_not_exempt(monkeypatch):
    _acc(monkeypatch)
    from src.seller_console import billing_store as bs, usage_meter as um
    store = {}
    monkeypatch.setattr(bs, "get_account", lambda sid: {"plan": store.get(sid, "free"), "token_balance": 0})
    monkeypatch.setattr(bs, "set_plan", lambda sid, plan: store.__setitem__(sid, plan) or {"plan": plan, "durable": True})
    monkeypatch.setattr(um, "is_exempt", lambda sid, email="": False)
    dry = RA.limits("x@example.com")
    assert dry["go"] is False and store == {}
    r = RA.limits("x@example.com", go=True)
    assert store == {"u-review-1": "pro"} and r["review_grant"]
    lim = list(r["after"].values())[0]["limits"]
    assert lim == {"collect": None, "translate": None, "precheck": None}


def test_missing_account_reported(monkeypatch):
    monkeypatch.setattr(RA, "find_account", lambda email: {"ok": False, "email": "ci…@gmail.com", "ids": [], "why": "그 이메일로 가입한 계정을 못 찾음"})
    for f in (RA.screens, RA.share_sim, RA.limits):
        assert f("x@example.com")["ok"] is False


def test_ops_registered():
    from src.services import oneshot_ops as O
    for op in ("review_limits", "review_screens", "review_share_sim"):
        assert op in O.OPS
