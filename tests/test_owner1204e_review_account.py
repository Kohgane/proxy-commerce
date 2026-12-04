"""감독 12-04 저녁 3 — 심사용 계정 견본 상품 심기 · 심사 메모 3단계 서버 기록 확인."""
import json

from src.seller_console import collect_history_store as S
from src.services import oneshot_ops as O
from src.services import review_account as R


def _acct(monkeypatch, uid="u-review-1204"):
    monkeypatch.setattr(R, "find_account", lambda email: {"ok": True, "email": "re…@example.com", "ids": [uid], "via": ["이메일 가입"],
                                                          "last_login_at": "2026-12-04T12:00:00+00:00"})
    return uid


def test_seed_dry_run_writes_nothing_and_go_adds_six_samples_without_listing_records(monkeypatch):
    uid = _acct(monkeypatch)
    dry = O._run({"op": "review_seed", "item_id": "review:dry", "email": "x@example.com"})
    assert dry["go"] is False and len(dry["would_add"]) == 6
    assert S.list_items(seller_ids={uid}, days=3650) == []
    res = O._run({"op": "review_seed", "item_id": "review:go", "email": "x@example.com", "go": True})
    assert res["added"] == 6
    rows = S.list_items(seller_ids={uid}, days=3650)
    assert len(rows) == 6 and {r["source"] for r in rows} == {"sample"}
    for r in rows:                                               # 마켓 등록 기록(가짜 판매중)은 심지 않는다
        ex = json.loads(r.get("extra_json") or "{}")
        assert not ex.get("uploaded") and ex.get("sample") is True and ex["images"][0].startswith("https://res.cloudinary.com/demo/")
    assert "x@example.com" not in json.dumps(res, ensure_ascii=False)    # 결과에 이메일 원문 없음


def test_check_reports_three_steps(monkeypatch):
    uid = _acct(monkeypatch, "u-review-chk")
    S.append(source="share", url="https://www.amazon.com/dp/B000000001", title="공유한 상품", image="", price="10", currency="USD",
             extra={}, seller_id=uid)
    out = O._run({"op": "review_check", "item_id": "review:chk", "email": "x@example.com"})
    assert out["step1_login"]["account"] is True
    assert out["step2_share"]["n"] == 1 and out["step3_list"]["n"] == 1


def test_unknown_email_is_honest(monkeypatch):
    monkeypatch.setattr(R, "find_account", lambda email: {"ok": False, "email": "…", "ids": [], "why": "그 이메일로 가입한 계정을 못 찾음"})
    assert O._run({"op": "review_seed", "item_id": "r", "email": "nobody@example.com", "go": True})["ok"] is False
