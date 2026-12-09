"""감독 12-09 밤 2·3·4 — `/seller/collect` 2.6초 · 수집기 요청마다 사용자 시트 · 메일 403 갈래 · 담기 도는 동안 밀림 진단.

운영 원문(12-09 21:21 KST · 느린 요청 기록):
    GET /seller/collect · 2411.5ms · db 68.6 · external 2195.9 · sheets.googleapis.com 4번 2122.4ms
`get_api_status`·`LocalizationService().is_configured()`는 환경값만 읽는다 — 바깥을 부른 건 소싱처 칩 목록(`list_sources`)이었다.

같은 유형: PC 수집기가 묻는 `/api/v1/collect/enrich/pending` 2.6~2.8초(시트 1번 1.9초) — 토큰 주인의 이메일을 얻으려고 사용자 시트를 통째로 읽었다.
"""
import pytest


@pytest.fixture(autouse=True)
def _clean():
    from src.utils import swr
    swr.clear()
    yield
    swr.clear()


# ── 수집 화면: 소싱처 칩 목록 ────────────────────────────────────────────────

def test_sources_view_reads_the_sheet_once_and_changes_forget_it(monkeypatch):
    from src.seller_console import my_sources_store as M
    reads = []

    def _strict():
        reads.append(1)
        return [{"domain": "b-shop.example", "label": "비숍"}, {"domain": "a-shop.example", "label": "에이숍"}]
    monkeypatch.setattr(M, "_SHEET_ID", "sheet-1")
    monkeypatch.setattr(M, "_list_strict", _strict)
    for _ in range(4):
        assert [r["domain"] for r in M.list_sources_view()] == ["b-shop.example", "a-shop.example"]   # 표시 이름(가나다) 순
    assert len(reads) == 1                                         # 화면 네 번 = 시트 한 번
    M._count_forget()                                              # 추가·삭제가 부르는 자리
    M.list_sources_view()
    assert len(reads) == 2


def test_sources_view_failure_does_not_wait_again_in_the_request(monkeypatch):
    from src.seller_console import my_sources_store as M
    from src.utils import swr
    reads = []

    def _boom():
        reads.append(1)
        raise RuntimeError("소싱처 시트를 열지 못함")
    monkeypatch.setattr(M, "_SHEET_ID", "sheet-1")
    monkeypatch.setattr(M, "_list_strict", _boom)
    monkeypatch.setattr(swr, "_spawn", lambda fn: None)            # 뒤에서 다시 읽기는 여기서 돌리지 않는다
    monkeypatch.setattr(M, "_in_memory", {})
    assert M.list_sources_view() == [] and M.list_sources_view() == []
    assert len(reads) == 1 and swr.peek(M._LIST_KEY) is None       # 실패는 값으로 기억되지 않고, 둘째 화면은 기다리지 않는다


def test_sources_view_without_a_sheet_is_the_plain_list(monkeypatch):
    from src.seller_console import my_sources_store as M
    monkeypatch.setattr(M, "_SHEET_ID", "")
    monkeypatch.setattr(M, "_in_memory", {"z.example": {"domain": "z.example", "label": "지숍"}})
    assert M.list_sources_view() == M.list_sources()


def test_collect_page_draws_chips_from_the_view_not_the_sheet(monkeypatch):
    from src.order_webhook import app
    from src.seller_console import my_sources_store as M

    def _never():
        raise AssertionError("수집 화면이 소싱처 시트를 통째로 읽었다")
    monkeypatch.setattr(M, "list_sources", _never)
    monkeypatch.setattr(M, "list_sources_view", lambda: [{"domain": "chip-only.example", "label": "칩으로만 보이는 가게"}])
    r = app.test_client().get("/seller/collect")
    assert r.status_code == 200
    assert "칩으로만 보이는 가게" in r.get_data(as_text=True)


def test_count_and_chips_share_one_sheet_read(monkeypatch):
    """대시보드의 소싱처 수와 수집 화면의 칩이 같은 줄을 쓴다 — 서버가 뜰 때 한 번 읽으면 둘 다 기다리지 않는다."""
    import src.order_webhook as OW
    from src.seller_console import billing_store as B, my_sources_store as M
    reads = []

    def _strict():
        reads.append(1)
        return [{"domain": "a-shop.example", "label": "에이숍"}]
    monkeypatch.setattr(B, "_SHEET_ID", None)
    monkeypatch.setattr(M, "_SHEET_ID", "sheet-1")
    monkeypatch.setattr(M, "_list_strict", _strict)
    assert OW._warm_screen_values()["sources"] is True
    assert M.count_view() == 1 and [r["domain"] for r in M.list_sources_view()] == ["a-shop.example"]
    assert len(reads) == 1


# ── 수집기: 토큰 주인의 이메일 ───────────────────────────────────────────────

class _Store:
    def __init__(self, email="owner@shop.example", boom=False):
        self.email, self.boom, self.reads = email, boom, 0

    def find_by_id(self, uid):
        self.reads += 1
        if self.boom:
            raise RuntimeError("시트 못 엶")
        return type("U", (), {"email": self.email})() if self.email else None


def test_token_email_reads_the_user_sheet_once_per_user(monkeypatch):
    from src.api import extension_api as E
    import src.auth.user_store as US
    st = _Store()
    monkeypatch.setenv("GOOGLE_SHEET_ID", "sheet-1")
    monkeypatch.setattr(US, "get_store", lambda: st)
    assert [E._token_email("u-1") for _ in range(5)] == ["owner@shop.example"] * 5
    assert st.reads == 1                                           # 수집기 요청 다섯 번 = 시트 한 번
    assert E._token_email("u-2") == "owner@shop.example" and st.reads == 2   # 사람마다 따로 기억
    assert E._token_email("") == "" and st.reads == 2


def test_token_email_failure_falls_back_to_no_alias_without_waiting_again(monkeypatch):
    from src.api import extension_api as E
    from src.utils import swr
    import src.auth.user_store as US
    st = _Store(boom=True)
    monkeypatch.setenv("GOOGLE_SHEET_ID", "sheet-1")
    monkeypatch.setattr(US, "get_store", lambda: st)
    monkeypatch.setattr(swr, "_spawn", lambda fn: None)
    assert E._token_email("u-1") == "" and E._token_email("u-1") == ""
    assert st.reads == 1


def test_token_email_without_a_sheet_reads_directly(monkeypatch):
    from src.api import extension_api as E
    import src.auth.user_store as US
    st = _Store(email="")
    monkeypatch.delenv("GOOGLE_SHEET_ID", raising=False)
    monkeypatch.setattr(US, "get_store", lambda: st)
    assert E._token_email("u-1") == "" and E._token_email("u-1") == ""
    assert st.reads == 2                                           # 시트가 없으면(개발·테스트) 기억하지 않는다


# ── 메일 발송 403 갈래 ───────────────────────────────────────────────────────

class _Resp:
    def __init__(self, body):
        self._b = body

    def json(self):
        return self._b


@pytest.mark.parametrize("message,want", [
    ("You can only send testing emails to your own email address (someone@mail.example). To send emails to other recipients, "
     "please verify a domain at resend.com/domains", "validation_error:testing_only"),
    ("The shop.example domain is not verified. Please, add and verify your domain.", "validation_error:domain_not_verified"),
    ("API key is invalid", "validation_error:key_invalid"),
    ("Something else entirely", "validation_error"),
])
def test_mail_error_is_named_by_branch_without_the_message_text(message, want):
    from src.notifications.email_resend import _err_name
    got = _err_name(_Resp({"name": "validation_error", "message": message}))
    assert got == want
    assert "@" not in got and "example" not in got                # 문구 원문(주소·도메인)은 싣지 않는다


def test_mail_error_name_survives_odd_bodies():
    from src.notifications.email_resend import _err_name
    assert _err_name(_Resp(["not", "a", "dict"])) == ""
    assert _err_name(_Resp({"message": "not verified"})) == "domain_not_verified"


# ── 진단: 수집 화면 이름 · 담기 도는 동안 밀림 ───────────────────────────────

def test_pagetime_knows_the_collect_page():
    from src.services import diag_export as D
    assert D._PAGES["collect"] == "/seller/collect"


def test_during_bg_opens_pages_while_the_read_core_runs_and_saves_nothing(monkeypatch):
    import time
    from src.order_webhook import app
    from src.seller_console import views as V
    from src.services import diag_export as D
    seen = []

    def _fake(url, translate=True):
        seen.append((url, translate))
        time.sleep(0.25)
        return {"title": "x", "images": ["a", "b"]}
    monkeypatch.setattr(V, "_collect_real_draft", _fake)
    monkeypatch.setattr(D, "_BG_URLS", ("https://one.example/p/1", "https://two.example/p/2"))
    out = D._during_bg(app, {}, ["m"])
    assert [u for u, _ in seen] == ["https://one.example/p/1", "https://two.example/p/2"]
    assert all(tr is False for _, tr in seen)                      # 번역은 돌리지 않는다
    assert len(out["baseline"]["m"]) == 3 and len(out["during"]["m"]) >= 1
    assert [s["host"] for s in out["bg"]["steps"]] == ["one.example", "two.example"]
    assert all(s["read"] and s["images"] == 2 for s in out["bg"]["steps"]) and out["bg"]["still_running"] is False
    assert out["summary"]["m"]["during"]["n"] == len(out["during"]["m"])


# ── 요청 표본(RSS 한 줄): 열 번째 요청마다 응답을 1초 붙잡던 DB 쓰기를 응답 길 밖으로 ─────────

def _probe_setup(monkeypatch, OW, async_on):
    import threading
    import time
    monkeypatch.setattr(OW, "_REQ_PROBE_EVERY", 3)
    monkeypatch.setattr(OW, "_REQ_PROBE_FLUSH_N", 2)
    monkeypatch.setattr(OW, "_REQ_PROBE", {"pending": 0, "flushed_at": time.monotonic(), "lock": threading.Lock()})
    monkeypatch.setattr(OW, "_REQ_PROBE_ASYNC", async_on)
    spawned, recorded = [], []
    monkeypatch.setattr(OW, "_req_probe_spawn", lambda fn: spawned.append(fn))
    monkeypatch.setattr(OW, "_req_probe_record", lambda ep, st: recorded.append((ep, st)))
    return spawned, recorded


def test_request_sample_is_written_behind_the_response(monkeypatch):
    """운영(12-10 00:30 KST · 뒤 작업 없음): `/seller/m?tab=more` 10번째 요청 1114.9ms — 서버 구간 합 143.97ms · 응답 뒤 훅에서
    `state_incr` + `record_tick`(DB 쓰기 둘)."""
    import src.order_webhook as OW
    spawned, recorded = _probe_setup(monkeypatch, OW, True)
    c = OW.app.test_client()
    assert c.get("/auth/login").status_code == 200
    assert spawned == [] and recorded == []                        # 아직 모을 때가 아니다(메모리에서 세기만)
    assert c.get("/auth/login").status_code == 200
    assert len(spawned) == 1 and recorded == []                    # 때가 됐다 — 응답 길에서는 쓰지 않고 뒤로 보낸다
    spawned[0]()
    assert len(recorded) == 1 and recorded[0][1] == 200 and recorded[0][0]   # 뒤에서: 엔드포인트 이름 · 상태만


def test_request_sample_inline_when_async_is_off(monkeypatch):
    import src.order_webhook as OW
    spawned, recorded = _probe_setup(monkeypatch, OW, False)
    c = OW.app.test_client()
    c.get("/auth/login")
    c.get("/auth/login")
    assert spawned == [] and len(recorded) == 1                    # 테스트·끈 환경은 예전처럼 그 자리에서


def test_request_sample_never_breaks_the_response(monkeypatch):
    import src.order_webhook as OW
    _probe_setup(monkeypatch, OW, True)
    monkeypatch.setattr(OW, "_req_probe_spawn", lambda fn: (_ for _ in ()).throw(RuntimeError("스레드 못 띄움")))
    c = OW.app.test_client()
    assert [c.get("/auth/login").status_code for _ in range(3)] == [200, 200, 200]
