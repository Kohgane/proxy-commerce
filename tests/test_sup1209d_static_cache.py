"""감독 12-09 아침 4 — 정적 파일이 캐시되게.

운영 머리글(12-09 09:01 KST): `/static/app.css` · `/seller/static/m_shell.js` 둘 다 `Cache-Control: public, max-age=604800`인데
`/seller/static/…`에만 `Vary: Cookie`가 붙어 있었다. 요청 격리 판정이 `/static/`으로 **시작하는** 경로만 건너뛰어
블루프린트 정적 파일에서 세션을 읽었기 때문이다. `Vary: Cookie`가 붙으면 세션 쿠키가 바뀔 때마다 브라우저·앱 웹뷰가 같은 파일을
다시 확인한다(7일 캐시가 헛돈다).
"""
import os

import pytest


@pytest.fixture()
def client():
    os.environ["SELLER_CONSOLE_AUTH"] = "0"
    from src.order_webhook import app
    c = app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = "u1"; s["user_role"] = "seller"
    return c


@pytest.mark.parametrize("path", ["/static/app.css", "/seller/static/m_shell.js", "/seller/static/seller.css"])
def test_static_files_are_cacheable_and_do_not_vary_by_cookie(client, path):
    r = client.get(path)
    assert r.status_code == 200
    assert "max-age=604800" in (r.headers.get("Cache-Control") or "") and "public" in r.headers.get("Cache-Control")
    assert "cookie" not in (r.headers.get("Vary") or "").lower(), r.headers.get("Vary")
    assert not r.headers.get("Set-Cookie")                         # 쿠키를 싣는 응답은 어디서도 캐시되지 않는다


def test_pages_still_vary_by_cookie_and_isolation_still_applies(client, monkeypatch):
    r = client.get("/seller/m")
    assert r.status_code == 200 and "cookie" in (r.headers.get("Vary") or "").lower()      # 화면은 사람마다 다르다 — 그대로
    # 격리는 그대로: 공유가 아닌 로그인 사람의 화면 요청은 빈 겹으로 시작하고, 정적 파일만 건너뛴다
    from src.order_webhook import app
    from src.seller_console import market_credentials as MC
    monkeypatch.setattr(MC, "_session_identity", lambda: "u1")
    monkeypatch.setattr(MC, "seller_is_shared", lambda ident: False)
    with app.test_request_context("/seller/m"):
        tok = MC.request_isolation_begin()
        assert tok is not None
        MC.request_isolation_end(tok)
    with app.test_request_context("/seller/static/m_shell.js"):
        assert MC.request_isolation_begin() is None


def test_pagetime_can_open_pages_at_the_same_moment(monkeypatch):
    """감독 12-09 아침 3 — 일꾼 1개에서 동시에 열면 얼마나 밀리는지 운영에서 잴 수 있다."""
    from src.services import diag_export as DX, today_card as TC
    monkeypatch.setattr(TC, "refresh_async", lambda stores: False)
    monkeypatch.setenv("ADMIN_USER_IDS", "owner-1")
    out = DX.build("pagetime", "admin|m,m-more,health|1|c")
    tg = out["together"]
    assert tg["n"] == 3 and set(tg["pages"]) == {"m", "m-more", "health"} and tg["wall_ms"] > 0
    assert all(v.get("status") == 200 for v in tg["pages"].values()), tg
    assert "together" not in DX.build("pagetime", "admin|m|1")
    assert "owner-1" not in str(out)


def test_relist_screen_reads_state_in_one_bundle_and_never_twice(monkeypatch):
    """감독 12-09 아침 3 — 판매 재개 화면(GET): 운영 실측 DB 12~14번(같은 칸을 2~3번씩) → 미리 읽기 한 번."""
    os.environ["SELLER_CONSOLE_AUTH"] = "0"
    from src.db import image_translate_queue_pg as st
    from src.services import today_card as TC
    import src.seller_console.views as V
    st.reset_for_tests()
    singles, manys = [], []
    real1, realn = st._fetch_text, st._fetch_many_text
    monkeypatch.setattr(st, "_fetch_text", lambda k: (singles.append(k) or real1(k)))
    monkeypatch.setattr(st, "_fetch_many_text", lambda ks: (manys.append(list(ks)) or realn(ks)))
    monkeypatch.setattr(V, "_is_admin_user", lambda: True)
    monkeypatch.setattr(TC, "refresh_async", lambda stores: False)
    from src.order_webhook import app
    c = app.test_client()
    with c.session_transaction() as s:
        s["user_role"] = "admin"; s["user_id"] = "u1"
    r = c.get("/seller/admin/smartstore-relist?store=chezgoga", headers={"Accept": "text/html"})
    assert r.status_code == 200
    assert len(manys) == 1 and "smartstore_relist:plan:chezgoga" in manys[0]      # 화면 처음에 한 번
    assert len(singles) == len(set(singles)), sorted(singles)                     # 미리 읽지 못한 칸도 두 번 읽지는 않는다
    assert [k for k in singles if k in set(manys[0])] == []
    st.reset_for_tests()


def test_relist_post_is_not_wrapped_and_non_admin_is_still_refused(monkeypatch):
    os.environ["SELLER_CONSOLE_AUTH"] = "0"
    from src.db import image_translate_queue_pg as st
    import src.seller_console.views as V
    manys = []
    realn = st._fetch_many_text
    monkeypatch.setattr(st, "_fetch_many_text", lambda ks: (manys.append(list(ks)) or realn(ks)))
    monkeypatch.setattr(V, "_is_admin_user", lambda: False)
    from src.order_webhook import app
    c = app.test_client()
    assert c.get("/seller/admin/smartstore-relist?store=chezgoga").status_code == 403 and manys == []      # 관리자가 아니면 읽지도 않는다
    assert c.post("/seller/admin/smartstore-relist", json={"action": "stop", "store": "chezgoga"}).status_code == 403 and manys == []
