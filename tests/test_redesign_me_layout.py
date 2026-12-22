"""tests/test_redesign_me_layout.py — 내 작업공간 화면 개편(2026-12-23)의 배치 계약.

제목(한국어 오버라인) → 지금 누구로 들어와 있는지 → 내 계정에 실제로 있는 값 한 줄씩 → 가끔 쓰는 것은 접어 둔 줄
→ 로그아웃 · 계정 삭제 → 서비스 정보 한 줄. 가입 정보를 못 찾은 세션에는 「로그인」 버튼을 두지 않는다 —
세션이 남아 있으면 로그인 화면이 다시 이리로 돌려보내 버튼이 제자리를 돈다(실측). 그래서 「로그아웃하고 다시 로그인」이다.
"""
from __future__ import annotations

import re
from pathlib import Path

TPL = Path("src/seller_console/templates/me.html")
CSS = Path("src/static/app.css")
MARK = "내 작업공간 화면 —"


class _U(dict):
    __getattr__ = dict.get


def _body() -> str:
    return re.sub(r"\{#.*?#\}|<!--.*?-->", "", TPL.read_text(encoding="utf-8"), flags=re.S)


def _block() -> str:
    css = CSS.read_text(encoding="utf-8")
    assert css.count(MARK) == 1, "내 작업공간 CSS 구획 표식이 하나가 아니다"
    return re.sub(r"/\*.*?\*/", "", "/*" + css.split(MARK, 1)[1], flags=re.S)


def _client(monkeypatch, record=None, **sess):
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "0")
    from src.auth import user_store as US
    monkeypatch.setattr(US, "get_store", lambda: type("S", (), {"find_by_id": staticmethod(lambda uid: record)})())
    from src.order_webhook import app
    c = app.test_client()
    with c.session_transaction() as s:
        s.update(sess)
    return c


def _page(html: str) -> str:
    return html[html.index('class="ac-page"'):html.index("</footer>", html.index('data-role="service-info"'))]


def test_every_new_class_has_a_rule():
    used = {t for attr in re.findall(r'class="([^"]*)"', TPL.read_text(encoding="utf-8"))
            for t in re.sub(r"\{%.*?%\}|\{\{.*?\}\}", " ", attr).split() if t.startswith("ac-")}
    defined = set(re.findall(r"\.(ac-[\w-]+)", _block()))
    assert len(used) > 50
    assert not used - defined, f"규칙 없는 이름: {sorted(used - defined)}"


def test_new_block_keeps_the_css_contract():
    block = _block().split("/* ─")[0]
    for banned in ("border-radius: 50%", "clip-path", "polygon(", "tabular-nums", "!important", "position: fixed"):
        assert banned not in block, f"금지 선언: {banned}"
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", block), "색을 토큰이 아니라 값으로 적었다"
    assert "var(--line)" not in block
    assert ".ac-avatar { flex: none; width: 56px; height: 56px; border-radius: var(--radius-pill);" in block
    outside = block.split("@media (prefers-reduced-motion: no-preference)")[0]
    assert "transition" not in outside, "움직임 줄이기 설정 밖에 전환이 있다"
    assert ".ac-page a:focus-visible, .ac-page summary:focus-visible" in block


def test_title_is_a_serif_h1_with_a_korean_overline():
    b = _body()
    assert b.count("<h1") == 1 and '<h1 class="h4 mb-0 fw-bold">내 작업공간</h1>' in b
    assert '<div class="console-kpi-label mb-1">내 계정</div>' in b and "MY WORKSPACE" not in b
    assert ".ac-page .ch-head .h4 { font-size: clamp(2rem, 3vw, 3rem); }" in _block()
    assert "op-card" not in b and "shadow-sm" not in b, "떠 있는 카드가 남았다"
    # 인라인 스타일은 옛 「이미지 자동 번역」 상자(다른 화면과 같은 조각)의 한 줄뿐 — 새로 늘리지 않는다.
    assert b.count("style=") == 1 and 'data-role="imgko-auto-paused" class="small mt-1 d-none" style=' in b
    assert "btn-primary" not in b


def test_session_without_a_record_says_so_and_offers_one_working_action(monkeypatch):
    html = _client(monkeypatch, None, user_id="u1", user_email="demo@goga.kr", user_name="데모 셀러").get("/seller/me").get_data(as_text=True)
    page = _page(html)
    state = page[page.index('data-role="account-state"'):page.index("</section>")]
    assert "<strong>데모 셀러</strong> 이름으로 들어와 있지만, 가입 정보를 찾지 못했습니다." in state
    assert '<form method="post" action="/auth/logout"' in state and "로그아웃하고 다시 로그인" in state
    assert "/auth/login" not in page and "/auth/signup" not in page, "세션이 남은 채로는 로그인 화면이 되돌려보낸다 — 제자리를 도는 버튼"
    assert "로그인한 사람만" not in page
    assert page.count("btn-cta") == 1, "주 행동(주황)은 화면에 하나"
    # 가입 정보가 없어도 이 세션 범위로 읽은 값은 그대로 보여 준다
    for label in ("내 요금제", "남은 충전량", "연동 마켓", "내 소싱처", "수집 상품"):
        assert f'<span class="ac-k">{label}</span>' in page
    # 가입 정보가 있어야 뜻이 있는 것은 그리지 않는다
    for hook in ('id="docs"', 'id="advancedCard"', 'data-role="account-delete-link"', 'data-role="imgko-auto"'):
        assert hook not in page


def test_no_session_offers_login(monkeypatch):
    page = _page(_client(monkeypatch, None).get("/seller/me").get_data(as_text=True))
    state = page[page.index('data-role="account-state"'):page.index("</section>")]
    assert "지금은 로그인하지 않고 보고 있습니다." in state
    assert re.findall(r'<a href="([^"]+)" class="btn btn-cta ac-cta">(.*?)</a>', state) == [("/auth/login?next=/seller/me", "로그인")]
    assert "/auth/logout" not in state and page.count("btn-cta") == 1


def test_signed_in_shows_real_account_facts_as_linked_rows(monkeypatch):
    from src.seller_console import billing_store, market_credentials as mc
    monkeypatch.setattr(billing_store, "get_account", lambda sid: {"plan": "plus", "token_balance": 17})
    markets = list(mc.SUPPORTED_MARKETS)
    monkeypatch.setattr(mc, "is_connected", lambda sid, m: markets.index(m) < 2)
    rec = _U(email="me@test.local", name="홍길동", role="seller", email_verified=True, social_accounts=[_U(provider="kakao")],
             created_at="2026-10-01T10:00:00", last_login_at="2026-12-22T09:00:00", avatar_url="")
    page = _page(_client(monkeypatch, rec, user_id="u-ac", user_email="me@test.local").get("/seller/me").get_data(as_text=True))
    assert 'data-role="account-state"' not in page and "btn-cta" not in page
    assert '<h2 class="ac-name">홍길동</h2>' in page and "me@test.local" in page and "이메일 인증 완료" in page
    assert "<dt>가입</dt><dd>2026-10-01</dd>" in page and "<dt>최근 접속</dt><dd>2026-12-22</dd>" in page
    rows = re.findall(r'<li class="ac-row">\s*<a class="ac-row-link" href="([^"]+)"[^>]*>(.*?)</a>', page, re.S)
    got = {re.search(r'class="ac-k">(.*?)<', r).group(1): (h, re.sub(r"<[^>]+>|\s+", "", r)) for h, r in rows}
    assert got["내 요금제"][0] == "/seller/billing" and "Plus활성" in got["내 요금제"][1] and "요금제관리" in got["내 요금제"][1]
    assert got["남은 충전량"] == ("/seller/billing", "남은충전량17충전량보기")
    assert got["연동 마켓"] == ("/seller/markets/connect", f"연동마켓2/{len(markets)}곳마켓연결")
    assert got["내 소싱처"][0] == "/seller/sourcing#registryDomainInput" and got["수집 상품"][0] == "/seller/collect/history"
    for href, name in (("/seller/settings", "기본 등록 마켓"), ("/seller/me/tokens", "연결 키 관리"), ("/seller/notifications", "알림 설정")):
        assert f'<a class="ac-link" href="{href}">{name}</a>' in page
    # 가끔 쓰는 것은 접어 둔 줄 — 들어오는 주소(#docs · #advancedCard)는 그대로 살아 있다
    for fold in ('<details class="ac-fold" id="docs" data-role="docs-card">', '<details class="ac-fold" id="advancedCard" data-role="advanced-card">',
                 '<details class="ac-fold" id="imgkoCard">', '<details class="ac-fold" id="socialCard">', '<details class="ac-fold" id="notifyCard">'):
        assert fold in page, fold
    assert "카카오 연결됨" in page and 'href="/auth/google/start"' in page and 'href="/auth/kakao/start"' not in page
    assert '<form method="post" action="/auth/logout" class="ac-acct-f">' in page and 'href="/seller/me/delete" data-role="account-delete-link"' in page


def test_folded_rows_open_when_linked_by_hash():
    b = _body()
    assert "el.closest('details.ac-fold')" in b and "window.addEventListener('hashchange', openTarget)" in b
    for i in ("docKind", "docNumber", "docIssuer", "docUntil", "advancedToggle"):
        assert f'id="{i}"' in b
    for role in ("doc-form", "doc-add", "doc-delete", "docs-list", "docs-empty", "advanced-toggle", "advanced-reason", "imgko-auto"):
        assert f'data-role="{role}"' in b


def test_service_links_are_one_quiet_footer_row(monkeypatch):
    html = _client(monkeypatch, None, user_id="u1").get("/seller/me").get_data(as_text=True)
    foot = html[html.index('<footer class="ac-foot" data-role="service-info">'):]
    foot = foot[:foot.index("</footer>")]
    assert re.findall(r'<a class="ac-link ac-link-quiet" href="([^"]+)"[^>]*>(.*?)</a>', foot) == [
        ("/terms", "이용약관"), ("/privacy", "개인정보처리방침"), ("/pricing", "플랜"), ("/contact", "문의")]
    assert "btn" not in foot
