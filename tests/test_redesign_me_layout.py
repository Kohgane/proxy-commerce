"""tests/test_redesign_me_layout.py — 내 작업공간 화면 개편(2026-12-23)의 배치 계약.

제목(한국어 오버라인) → 지금 누구로 들어와 있는지 → 내 계정에 실제로 있는 값 한 줄씩 → 가끔 쓰는 것은 접어 둔 줄
→ 로그아웃 · 계정 삭제 → 서비스 정보 한 줄.

상태는 셋이다. 가입 기록(옛 시트)이 있으면 전부, 기록은 없지만 로그인해 있으면(이메일+비밀번호 계정은 PG에만 산다 ·
시트에 닿지 못한 때) 로그인이 쥔 이름 · 이메일로 같은 화면을 그리고 기록이 있어야 아는 것만 뺀다 — 다시 로그인해도
달라지지 않으므로 「로그아웃하고 다시 로그인」을 시키지 않는다. 로그인하지 않았을 때만 한 줄과 「로그인」 하나.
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
    assert b.count("<h1") == 1 and '<h1 class="h4 mb-0 fw-bold">{{ tx(\'내 작업공간\') }}</h1>' in b
    assert '<div class="console-kpi-label mb-1">{{ tx(\'내 계정\') }}</div>' in b and "MY WORKSPACE" not in b
    # 제목 크기는 주문 · 마켓 · 정산과 같은 한 줄(`.ch-head .h4`)에서 받는다 — 이 화면에서만 줄이지 않는다.
    assert not re.search(r"\.ac-page \.ch-head \.h4[^{}]*\{[^}]*font-size", _block())
    assert ".ac-page .ch-head .h4 { word-break: keep-all; overflow-wrap: anywhere; }" in _block()
    assert "op-card" not in b and "shadow-sm" not in b, "떠 있는 카드가 남았다"
    # 인라인 스타일은 옛 「이미지 자동 번역」 상자(다른 화면과 같은 조각)의 한 줄뿐 — 새로 늘리지 않는다.
    assert b.count("style=") == 1 and 'data-role="imgko-auto-paused" class="small mt-1 d-none" style=' in b
    assert "btn-primary" not in b


def _signed_in_without_record(page):
    assert 'data-role="account-state"' not in page and "btn-cta" not in page, "로그인한 사람에게 주황 버튼으로 다시 로그인을 시킨다"
    for lie in ("가입 정보를 찾지 못했습니다", "다시 로그인", "로그인한 사람만", "/auth/login", "/auth/signup"):
        assert lie not in page, lie
    assert '<form method="post" action="/auth/logout" class="ac-acct-f">' in page
    assert 'href="/seller/me/delete" data-role="account-delete-link"' in page
    for label in ("내 요금제", "연결한 마켓", "내 소싱처", "수집 상품"):
        assert f'<span class="ac-k">{label}</span>' in page
    for hook in ('id="docs"', 'id="advancedCard"', 'data-role="imgko-auto"', 'id="notifyCard"'):
        assert hook in page, hook
    # 가입 기록이 있어야 아는 것은 지어내지 않는다 — 소셜 연결 · 가입일 · 최근 접속
    assert 'id="socialCard"' not in page and "/start" not in page and "<dt>가입</dt>" not in page
    assert 'data-role="account-partial"' in page and "지금 확인되지 않아 적지 않았습니다" in page


def test_password_account_session_is_a_signed_in_screen(monkeypatch):
    """이메일+비밀번호 계정은 옛 시트에 없다 — 그래도 로그인한 사람이다. 다시 로그인시켜도 같은 화면이라 시키지 않는다."""
    from src.db import password_accounts_pg as pa
    monkeypatch.setattr(pa, "_enabled", lambda: False)   # 메모리 저장소만 — 실제 DB에 쓰지 않는다
    pa.reset_for_tests()
    try:
        pa.create(user_id="u-pw", email="pw@test.local", password_hash="x", name="김판매", email_verified=True)
        html = _client(monkeypatch, None, user_id="u-pw", user_email="pw@test.local", user_name="김판매").get("/seller/me").get_data(as_text=True)
    finally:
        pa.reset_for_tests()
    page = _page(html)
    _signed_in_without_record(page)
    me = page[page.index('data-role="account-session"'):]
    me = me[:me.index("</section>")]
    assert '<h2 class="ac-name">김판매</h2>' in me and "pw@test.local" in me and "이메일 인증 완료" in me


def test_session_without_any_record_does_not_guess_verification(monkeypatch):
    """시트에도 PG에도 없는 로그인(시트 장애 · 진단 세션) — 이름 · 이메일은 로그인이 쥔 값, 인증 여부는 모르면 안 쓴다."""
    from src.db import password_accounts_pg as pa
    monkeypatch.setattr(pa, "_enabled", lambda: False)   # 메모리 저장소만 — 실제 DB에 쓰지 않는다
    pa.reset_for_tests()
    try:
        pa.create(user_id="someone-else", email="demo@goga.kr", password_hash="x", name="남", email_verified=True)
        html = _client(monkeypatch, None, user_id="u1", user_email="demo@goga.kr", user_name="데모 셀러").get("/seller/me").get_data(as_text=True)
    finally:
        pa.reset_for_tests()
    page = _page(html)
    _signed_in_without_record(page)
    assert '<h2 class="ac-name">데모 셀러</h2>' in page and "demo@goga.kr" in page
    assert "이메일 인증 완료" not in page and "이메일 미인증" not in page, "남의 행이나 모르는 값으로 인증 여부를 적었다"


def test_docs_table_and_form_do_not_break_mid_word():
    """관리자 서류 표의 짧은 칸은 끊기지 않고(1024 실측: 「유/효」 「2027-12-/31」), 서류 넣는 칸의 「종류」는 어느 폭에서나 한 줄을 다 쓴다."""
    block, b = _block(), _body()
    assert ".ac-page .ac-table > thead > tr > th, .ac-page .ac-table .ac-td-s { white-space: nowrap; }" in block
    assert ".ac-page .table-responsive > table.ac-table { --bs-table-bg: transparent; min-width: 54rem;" in block
    assert b.count('class="ac-td-s"') == 4
    assert ".ac-doc-form { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr));" in block
    assert block.count(".ac-doc-form {") == 1, "폭마다 다른 칸 나눔이 다시 생겼다"
    assert ".ac-f-kind, .ac-f-num { grid-column: 1 / -1; }" in block
    assert '<span class="ac-doc-d">· ' not in b, "줄이 바뀌면 가운뎃점으로 시작하는 줄이 생긴다"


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
    assert "남은 충전량" not in got and "충전량" not in page       # 쓰이지 않는 수는 보이지 않는다(2차 56)
    assert got["연결한 마켓"] == ("/seller/markets/connect", f"연결한마켓2/{len(markets)}곳마켓연결")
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
        ("/terms", "이용약관"), ("/privacy", "개인정보처리방침"), ("/pricing", "요금제"), ("/contact", "문의")]
    assert "btn" not in foot
