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


def test_pages_still_vary_by_cookie_and_isolation_still_applies(client):
    r = client.get("/seller/m")
    assert r.status_code == 200 and "cookie" in (r.headers.get("Vary") or "").lower()      # 화면은 사람마다 다르다 — 그대로
    src = open("src/seller_console/market_credentials.py", encoding="utf-8").read()
    body = src[src.index("def request_isolation_begin"):src.index("def request_isolation_end")]
    assert '"/static/" in request.path' in body and "_ENV_OVERLAY.set({})" in body         # 정적만 건너뛰고 격리는 그대로
