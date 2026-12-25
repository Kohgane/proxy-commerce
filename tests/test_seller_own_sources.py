"""「내 소싱처」 — 셀러마다 자기 목록. 남의 목록·오너 등록소는 보이지도 바뀌지도 않는다."""
import pytest

from src.seller_console import own_sources as own

A, B = "u_src_seller_a", "u_src_seller_b"


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    calls = []
    monkeypatch.setattr(own, "probe_collectability",
                        lambda v: calls.append(v) or {"status": "open", "adapter_name": "generic_og", "detail": "확인"})
    for who in (A, B):
        own.forget(who)
    yield calls
    for who in (A, B):
        own.state.state_delete("own_sources:" + who)


@pytest.fixture
def client(monkeypatch):
    from src.order_webhook import app
    from src.seller_console import views
    monkeypatch.setattr(views, "_AUTH_ENABLED", True)
    app.config["TESTING"] = True

    def login(uid, role="seller"):
        c = app.test_client()
        with c.session_transaction() as s:
            s["user_id"], s["user_email"], s["user_role"] = uid, f"{uid}@seller.invalid", role
        return c
    return login


def test_each_seller_has_a_separate_list():
    own.add(A, "https://www.brand-a.com/item/1", label="가게 A")
    own.add(B, "brand-b.co.kr")
    assert [r["domain"] for r in own.rows(A)] == ["brand-a.com"]
    assert [(r["domain"], r["label"]) for r in own.rows(B)] == [("brand-b.co.kr", "brand-b.co.kr")]
    assert own.remove(B, "brand-a.com") is False and len(own.rows(A)) == 1
    assert own.remove(A, "https://brand-a.com/") is True and own.rows(A) == []


def test_adding_again_keeps_the_name_and_date():
    first = own.add(A, "brand-a.com", label="단골", note="메모")
    again = own.add(A, "https://brand-a.com/other")
    assert (again["label"], again["note"], again["created_at"]) == ("단골", "메모", first["created_at"])
    assert len(own.rows(A)) == 1


@pytest.mark.parametrize("bad", ["", "abc", "https://<b>x.com", "a b.com", "x@y.com", "javascript:alert(1)", "a." + "b" * 300 + ".com"])
def test_not_an_address(bad, clean):
    with pytest.raises(ValueError):
        own.add(A, bad)
    assert own.rows(A) == [] and clean == []


def test_limit_and_missing_identity(monkeypatch, clean):
    monkeypatch.setattr(own, "MAX_ROWS", 2)
    own.add(A, "a1.com")
    own.add(A, "a2.com")
    n = len(clean)
    with pytest.raises(own.LimitReached):
        own.add(A, "a3.com")
    assert len(clean) == n                                              # 다 찼으면 바깥에 묻지 않는다
    own.add(A, "a1.com", label="이름 바꾸기")                            # 있는 것은 고칠 수 있다
    for who in ("", "default", None):
        with pytest.raises(ValueError):
            own.rows(who)


def test_screens_show_and_change_only_my_list(client, monkeypatch):
    from src.seller_console import my_sources_store as mss
    monkeypatch.setattr(mss, "list_sources", lambda: [{"domain": "owner-only.invalid", "label": "오너것"}])
    monkeypatch.setattr(mss, "list_sources_view", lambda: [{"domain": "owner-only.invalid", "label": "오너것"}])
    a, b = client(A), client(B)
    r = a.post("/seller/sourcing/my-sources", data={"action": "add", "domain": "brand-a.com", "label": "가게 에이"})
    assert r.status_code == 302
    hub = a.get("/seller/sourcing").get_data(as_text=True)
    assert "가게 에이" in hub and 'href="https://brand-a.com"' in hub and "오너것" not in hub
    assert "brand-a.com" in a.get("/seller/collect").get_data(as_text=True)
    assert '<span class="ac-v-n">1</span><span class="ac-v-of">곳</span>' in a.get("/seller/me").get_data(as_text=True)
    assert [s["domain"] for s in a.get("/seller/sourcing/my-sources?format=json").get_json()["sources"]] == ["brand-a.com"]
    for path in ("/seller/sourcing", "/seller/collect"):
        assert "brand-a.com" not in b.get(path).get_data(as_text=True)
    assert b.post("/seller/sourcing/my-sources/remove", json={"domain": "brand-a.com"}).get_json() == {"ok": False}
    assert a.post("/seller/sourcing/my-sources/remove", json={"domain": "brand-a.com"}).get_json() == {"ok": True}
    bad = a.post("/seller/sourcing/registry/add", json={"url": "abc"})
    assert bad.status_code == 400 and "example.com" in bad.get_json()["error"]


def test_read_failure_is_not_shown_as_empty(client, monkeypatch):
    def broken(_owner):
        raise RuntimeError("db")
    monkeypatch.setattr(own, "rows", broken)
    html = client(A).get("/seller/sourcing").get_data(as_text=True)
    assert "소싱처 목록을 불러오지 못했어요" in html and "등록된 소싱처가 없습니다" not in html


def test_account_delete_forgets_the_list(monkeypatch):
    from src.services import account_delete as ad
    own.add(A, "brand-a.com")
    own.add(B, "brand-b.com")
    saved = [{"id": "r1", "user_id": A, "email": "", "state": "requested"}]
    monkeypatch.setattr(ad, "rows", lambda: saved)
    monkeypatch.setattr(ad, "_save", lambda rs: None)
    assert ad.execute("r1", "owner")["steps"]["sources"] == "삭제 1"
    assert own.rows(A) == [] and len(own.rows(B)) == 1
