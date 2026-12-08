"""감독 12-08 — 품절이라 못 보낸 줄(재입고 대기)은 「오늘 누를 것 · 해외 출고지 맞추기」 건수에 넣지 않는다.

배경: 고코스모스에서 판매중·판매중지 줄 589건은 다 맞췄는데, 품절 114건 때문에 「해외 출고지 맞추기 114건 · 지금」이 계속 떠 있었다.
눌러도 114건 전부 건너뛴다(네이버는 품절 상품 수정을 안 받는다). 그 줄은 판매중이 되면 매일 실측 뒤 자동으로 맞춘다.
"""
from src.services import owner_today as OT


def _d(held, switched=(1,), run=None):
    return {"ship": {"targets": [{"origin_no": 1}, {"origin_no": 2}, {"origin_no": 3}, {"origin_no": 4}]},
            "ship_switched": [{"origin_no": o} for o in switched], "ship_held": list(held),
            "ship_run": run or {"state": "done", "done": [{"ok": True}]}}


def _ship(d):
    return next(s for s in OT.steps(d)["steps"] if s["key"] == "ship")


def test_held_rows_are_not_things_to_press():
    s = _ship(_d(held=[2, 3, 4]))
    assert s["n"] == 0
    assert s["done"] is True
    assert "재입고 대기 3" in s["sub"]


def test_only_sendable_rows_are_counted():
    s = _ship(_d(held=[3]))
    assert s["n"] == 2          # 2 · 4번은 아직 보낼 수 있다
    assert s["done"] is False
    assert "재입고 대기 1" in s["sub"]


def test_no_held_rows_keeps_old_count_and_no_note():
    s = _ship(_d(held=[]))
    assert s["n"] == 3
    assert s["sub"] == ""


def test_held_row_already_switched_is_not_double_counted():
    # 재입고 뒤 자동으로 맞춘 줄은 바꾼 목록에 있다 — 대기로 세지 않는다
    s = _ship(_d(held=[1, 2], switched=(1,)))
    assert s["n"] == 2
    assert "재입고 대기 1" in s["sub"]


def test_held_origins_reads_without_seeding(monkeypatch):
    from src.services import ss_ship_switch as SS

    class _St:
        def __init__(self):
            self.sets = 0

        def state_get(self, k):
            return {"rows": {"11": {}, "12": {}}} if k == SS.HELD_KEY.format("gocosmos") else None

        def state_set(self, k, v):
            self.sets += 1

    st = _St()
    monkeypatch.setattr(SS, "_st", lambda: st)
    assert SS.held_origins("gocosmos") == {"11", "12"}
    assert SS.held_origins("chezgoga") == set()
    assert st.sets == 0


def test_screen_shows_wait_note_and_excludes_held_from_rest():
    import re
    src = open("src/seller_console/templates/admin_relist.html", encoding="utf-8").read()
    assert "rejectattr('origin_no', 'in', held_o)" in src
    assert re.search(r'data-role="rl-ship-held">재입고 대기 \{\{ held_o\|length \}\}건', src)
