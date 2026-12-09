"""감독 12-09 아침 — 심사 계정으로 잰 목록 탭(`/seller/collect/history`) 6.4~7.4초.

운영 실측(12-09 09:50 KST · 심사 계정 · 로그인 없이 세션만): 바깥 호출 5.93~5.95초 · DB 0.2~0.35초(3~4번).
바깥 = 구글 시트 4번(번역 무료 횟수 2 · 그룹 1 · 요금제 1). 요금제는 #1127에서 뺐고, 여기서 나머지 셋을 뺀다.

- 표시용 값은 기억한다(5분 · 묵으면 뒤에서) — 목록을 열 때마다 시트를 읽지 않는다.
- 횟수가 늘거나 그룹을 만들고 지우면 그 셀러의 기억이 지워진다.
- **한도를 막는 자리(번역 실행)는 원본을 읽는다.**
"""
import os

import pytest


@pytest.fixture(autouse=True)
def _clean():
    from src.utils import swr
    swr.clear()
    yield
    swr.clear()


class _WS:
    def __init__(self, rows):
        self.rows, self.reads = rows, 0

    def get_all_records(self):
        self.reads += 1
        return [dict(r) for r in self.rows]


def test_translation_view_reads_the_sheet_once_and_limit_check_reads_the_original(monkeypatch):
    from src.seller_console import translation_usage as T
    ws = _WS([{"seller_id": "u1", "free_used": 7}])
    monkeypatch.setattr(T, "_SHEET_ID", "sheet-1")
    monkeypatch.setattr(T, "_get_worksheet", lambda: ws)
    lim = T.free_limit()
    for _ in range(4):
        assert T.view("u1") == {"limit": lim, "used": 7, "remaining": max(0, lim - 7)}
    assert ws.reads == 1                                           # 화면 네 번 = 시트 한 번(예전엔 화면마다 두 번)
    assert T.get_used("u1") == 7 and ws.reads == 2                 # 한도를 막는 자리는 원본


def test_increment_forgets_the_view(monkeypatch):
    from src.seller_console import translation_usage as T
    from src.utils import swr
    ws = _WS([{"seller_id": "u1", "free_used": 1}])
    monkeypatch.setattr(T, "_SHEET_ID", "sheet-1")
    monkeypatch.setattr(T, "_get_worksheet", lambda: ws)
    assert T.used_view("u1") == 1 and swr.peek(T.VIEW_KEY) == {"u1": 1}
    ws.get_all_values = lambda: [["seller_id", "free_used"], ["u1", "1"]]
    ws.update_cell = lambda r, c, v: ws.rows[0].update({"free_used": int(v)})
    assert T.increment("u1", 2) == 3
    assert swr.peek(T.VIEW_KEY) is None and T.used_view("u1") == 3


def test_translation_view_failure_is_not_remembered_as_zero(monkeypatch):
    from src.seller_console import translation_usage as T
    from src.utils import swr
    monkeypatch.setattr(T, "_SHEET_ID", "sheet-1")
    tries = []
    monkeypatch.setattr(T, "_get_worksheet", lambda: tries.append(1) or (_ for _ in ()).throw(RuntimeError("429")))
    assert T.used_view("u1") == 0 and T.used_view("u1") == 0       # 예전과 같은 폴백
    assert tries == [1] and swr.peek(T.VIEW_KEY) is None


def test_groups_view_is_remembered_and_forgotten_on_create_and_delete(monkeypatch):
    from src.seller_console import collect_groups as G
    from src.utils import swr
    ws = _WS([{"id": "g1", "seller_id": "u1", "name": "가방", "created_at": "2026-12-01"},
              {"id": "g2", "seller_id": "u2", "name": "남의 것", "created_at": "2026-12-02"}])
    monkeypatch.setattr(G, "_SHEET_ID", "sheet-1")
    monkeypatch.setattr(G, "_get_worksheet", lambda: ws)
    assert G.list_groups_view("u1") == [{"id": "g1", "name": "가방"}]
    got = G.list_groups_view("u1"); got.append({"id": "x"}); got[0]["name"] = "고침"
    assert G.list_groups_view("u1") == [{"id": "g1", "name": "가방"}] and ws.reads == 1      # 받은 값을 고쳐도 기억은 그대로
    ws.append_row = lambda row: ws.rows.append({"id": row[0], "seller_id": row[1], "name": row[2], "created_at": row[3]})
    g = G.create_group("u1", "시계")
    assert g and swr.peek(G.VIEW_KEY) is None
    assert [x["name"] for x in G.list_groups_view("u1")] == ["시계", "가방"]
    from tests._ast_probe import calls_in
    assert "_forget" in calls_in(G.delete_group) and "_forget" in calls_in(G.create_group)


def test_one_sheet_read_serves_every_seller_and_boot_warms_it(monkeypatch):
    """배포 뒤 첫 목록 화면도 시트를 기다리지 않게 — 한 번 읽으면 모든 셀러 · 서버가 뜰 때 미리."""
    import src.order_webhook as OW
    from src.seller_console import translation_usage as T, collect_groups as G
    ws_t = _WS([{"seller_id": "u1", "free_used": 7}, {"seller_id": "u2", "free_used": 2}])
    ws_g = _WS([{"id": "g1", "seller_id": "u1", "name": "가방", "created_at": "1"}, {"id": "g2", "seller_id": "u2", "name": "시계", "created_at": "2"}])
    monkeypatch.setattr(T, "_SHEET_ID", "sheet-1"); monkeypatch.setattr(T, "_get_worksheet", lambda: ws_t)
    monkeypatch.setattr(G, "_SHEET_ID", "sheet-1"); monkeypatch.setattr(G, "_get_worksheet", lambda: ws_g)
    out = OW._warm_screen_values()
    assert out["translation_usage"] is True and out["collect_groups"] is True and (ws_t.reads, ws_g.reads) == (1, 1)
    assert T.used_view("u1") == 7 and T.used_view("u2") == 2 and T.used_view("없는셀러") == 0
    assert [g["name"] for g in G.list_groups_view("u1")] == ["가방"] and [g["name"] for g in G.list_groups_view("u2")] == ["시계"]
    assert (ws_t.reads, ws_g.reads) == (1, 1)                      # 그 뒤로는 어느 셀러가 열어도 시트를 안 부른다


def test_without_a_sheet_nothing_is_remembered(monkeypatch):
    from src.seller_console import translation_usage as T, collect_groups as G
    monkeypatch.setattr(T, "_SHEET_ID", None)
    monkeypatch.setattr(G, "_SHEET_ID", None)
    monkeypatch.setitem(T._in_memory, "u9", 4)
    assert T.used_view("u9") == 4
    T._in_memory["u9"] = 5
    assert T.used_view("u9") == 5


def test_list_page_uses_the_views(monkeypatch):
    import src.seller_console.views as V
    from tests._ast_probe import calls_in
    called = calls_in(V.collect_history)
    assert "translation_usage.view" in called and "list_groups_view" in called
    assert "get_used" not in called and "list_groups" not in called and "remaining" not in called
    os.environ["SELLER_CONSOLE_AUTH"] = "0"
    from src.order_webhook import app
    r = app.test_client().get("/seller/collect/history", headers={"Accept": "text/html"})
    assert r.status_code == 200                                    # 화면은 그대로 그려진다


def test_list_page_never_waits_again_after_a_failed_read(monkeypatch):
    """#1130과 같은 규칙: 한 번 실패한 화면용 읽기는 그 자리에서 다시 읽지 않는다(뒤에서 다시 읽고, 폴백은 예전 그대로)."""
    from src.seller_console import translation_usage as T, collect_groups as G
    from src.utils import swr
    spawned = []
    monkeypatch.setattr(swr, "_spawn", lambda key, loader: spawned.append(key))
    tries = []
    for mod in (T, G):
        monkeypatch.setattr(mod, "_SHEET_ID", "sheet-1")
        monkeypatch.setattr(mod, "_get_worksheet", lambda m=mod: tries.append(m.__name__) or (_ for _ in ()).throw(RuntimeError("429")))
    for _ in range(3):
        assert T.used_view("u1") == 0 and G.list_groups_view("u1") == []
    assert len(tries) == 2                                         # 모듈마다 처음 한 번만
    swr._FAIL.update({k: 0.0 for k in list(swr._FAIL)})            # 실패 창이 지나도
    assert T.used_view("u1") == 0 and G.list_groups_view("u1") == [] and len(tries) == 2
    assert sorted(spawned) == sorted([T.VIEW_KEY, G.VIEW_KEY])     # 뒤에서 한 번씩만 다시 읽는다
