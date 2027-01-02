"""tests/test_round2_settings_account_1230.py — 12-30 사용성 2차(설정·계정) 44~57.

내 작업공간 · 안내 글 · 연결 키 · 요금제 · 계정 삭제 · 운영 현황에서 판매자가 걸리던 자리를 잠근다:
세지 못한 수집 수가 0으로 보임(44) · 아이폰 안내의 엇갈린 사진과 빈 상자(45) · 폰에서 옆으로 밀리는 발급 표(46) ·
안쪽 낱말이 든 소싱처 표(47) · 계정 번호부터 내미는 「열 수 없어요」(48) · 연결 키 화면의 개발 낱말(49) ·
복사할 수 없는 허용 주소(50) · 다섯 달 묵은 업데이트 소식(51) · 한 화면의 주황 단추 둘(52) ·
저장 단추와 같은 색의 삭제 단추(53) · 한국어 화면에 섞인 영어 몇 낱말(54) · 좁은 누르는 자리(55) ·
쓰이지 않는 「남은 충전량」(56) · 색 점뿐인 마켓 신호(57).

동작은 Flask 시험 클라이언트로, 문구·배치는 템플릿·CSS로 본다(파이썬 소스는 글자로 읽지 않는다).
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TPL = ROOT / "src" / "seller_console" / "templates"
SHOTS = ROOT / "src" / "seller_console" / "static" / "help" / "iphone"
CSS = (ROOT / "src" / "static" / "app.css").read_text(encoding="utf-8")
BLOCK = CSS[CSS.index("/* 12-30 감독(사용성 2차 · 설정·계정 44~57) */"):]
SELLER = "r2s-seller"


def _t(name: str) -> str:
    return (TPL / name).read_text(encoding="utf-8")


def _shown(html: str) -> str:
    """화면에 보이는 글자만(주석·스크립트 제외)."""
    html = re.sub(r"\{#.*?#\}|<!--.*?-->|<script\b.*?</script>|<style\b.*?</style>", " ", html, flags=re.S)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))


def _main(html: str) -> str:
    return html.split("<main", 1)[-1].split("</main>", 1)[0]


@pytest.fixture()
def seller(monkeypatch):
    """마켓을 하나도 연결하지 않은 일반 판매자(로그인 게이트 ON)."""
    from src.order_webhook import app  # noqa: F401
    from src.seller_console import market_credentials as mc, views
    monkeypatch.setenv("ADMIN_EMAILS", "owner@example.com")
    monkeypatch.setenv("ADMIN_USER_IDS", "owner-1")
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "1")
    monkeypatch.delenv("FAMILY_EMAILS", raising=False)
    monkeypatch.setattr(views, "_AUTH_ENABLED", True)
    monkeypatch.setattr(mc, "_load_all", lambda sid: {})
    monkeypatch.setattr(mc, "_shared_cache", {}, raising=False)
    from tests.test_z7_orders_scope import _client
    return _client(SELLER, "r2s@example.com")


# ── 44: 세지 못한 수집 수는 0이 아니라 빈칸 ───────────────────────────────────────

def _count_cell(html: str) -> str:
    cell = re.search(r'data-role="collected-count">(.*?)</span>\s*(?:</a>|<span class="ac-go")', html, re.S)
    assert cell, "수집 상품 칸이 없다"
    return re.sub(r"<[^>]+>|\s+", "", cell.group(1))


def test_44_collected_count_is_the_real_number(seller):
    from src.seller_console import collect_history_store as ch
    for i in range(2):
        ch.append(source="extension", url=f"https://www.example-shop.com/products/r2s-{i}", title=f"시험 상품 {i}",
                  price="10", currency="USD", seller_id=SELLER, extra={})
    html = seller.get("/seller/me").get_data(as_text=True)
    assert _count_cell(html).startswith("2")


def test_44_failed_count_shows_no_number(seller, monkeypatch):
    from src.seller_console import collect_history_store as ch

    def _boom(*a, **k):
        raise RuntimeError("down")
    monkeypatch.setattr(ch, "summary", _boom)
    r = seller.get("/seller/me")
    assert r.status_code == 200
    assert _count_cell(r.get_data(as_text=True)) == "", "세지 못했는데 숫자를 적었다"
    assert "{% if collected_count is not none %}" in _t("me.html")


# ── 45: 아이폰 안내 사진 ───────────────────────────────────────────────────────

def test_45_iphone_guide_has_no_empty_boxes_and_no_stray_captures(seller):
    names = {p.name for p in SHOTS.glob("*.png")}
    assert {"a1.png", "a2.png", "b3.png"} <= names and not ({"a3.png", "b1.png", "b2.png"} & names)
    tpl = re.sub(r"\{#.*?#\}", " ", _t("guide_iphone.html"), flags=re.S)
    assert "화면 사진 준비 중" not in tpl and "홈 화면에 올리는 방법은" not in tpl and "ig-shot-empty" not in tpl
    inst = seller.get("/seller/guide/iphone").get_data(as_text=True)
    assert "화면 사진 준비 중" not in inst and "(캡처 참고)" not in inst
    assert re.findall(r'data-role="shot-(a\d)"', inst) == ["a1", "a2"]
    use = seller.get("/seller/guide/iphone/use").get_data(as_text=True)
    assert re.findall(r'data-role="shot-(b\d)"', use) == ["b3"] and "화면 사진 준비 중" not in use
    # 성공 단계의 사진은 성공 화면 — 실패 화면을 찍은 옛 b3은 b2(「담았어요」)로 바뀌었다
    step3 = use[use.index("「담았어요」 화면이 나오면 성공입니다."):]
    assert 'data-role="shot-b3"' in step3[:1500]
    for img in re.findall(r'<img[^>]*help/iphone/[^>]*>', inst + use):
        assert re.search(r'alt="[^"]{4,}"', img), img


# ── 46 · 50: 마켓 연결 안내(폰 표 · 허용 주소 복사 · 화살표) ────────────────────────────

def test_46_field_tables_wrap_on_phone_instead_of_scrolling():
    assert "guide-fieldmap" in _t("markets_guide.html")
    m = re.search(r"@media \(max-width: 767\.98px\) \{\s*\.op-card \.table-responsive > table\.guide-fieldmap \{([^}]*)\}\s*"
                  r"\.op-card \.table-responsive > table\.guide-fieldmap th, \.op-card \.table-responsive > table\.guide-fieldmap td \{([^}]*)\}", BLOCK)
    assert m, "폰 표 규칙 없음"
    assert "min-width: 0" in m.group(1) and "table-layout: fixed" in m.group(1)
    assert "white-space: normal" in m.group(2) and "overflow-wrap: anywhere" in m.group(2)


def test_50_allow_addresses_can_be_copied_and_unknown_one_offers_contact(seller, monkeypatch):
    tpl = _t("markets_guide.html")
    assert tpl.count('data-role="copy-ip">복사</button>') == 2 and "navigator.clipboard" in tpl
    assert "[data-role=\"copy-ip\"]" in tpl and "pcToast" in tpl
    assert '<a class="kgp-tap" href="/contact" data-role="allow-ip-ask">문의</a>해 주시면 알려 드려요.' in tpl
    assert "@media (max-width: 575.98px) { .guide-step:not(:last-child)::after { content: none; } }" in BLOCK
    # 주소는 이 테스트가 정한다 — 안 정하면 화면이 바깥 주소 조회(인터넷)와 프로세스에 남은 조회 결과에 기대고, 도는 곳·순서마다 답이 달라진다.
    from src import market_relay as mr
    from src.seller_console import views as V
    monkeypatch.setattr(mr, "_naver_endpoint", lambda: None)
    monkeypatch.setenv("MARKET_RELAY_IP", "203.0.113.20")
    monkeypatch.setenv("SERVER_OUTBOUND_IP", "203.0.113.10, 203.0.113.11")
    html = seller.get("/seller/markets/guide").get_data(as_text=True)
    box = _main(html)
    codes = re.findall(r"<code>(\d{1,3}(?:\.\d{1,3}){3})</code>", box)
    assert codes == ["203.0.113.20", "203.0.113.10", "203.0.113.11"], codes
    assert box.count('data-role="copy-ip">복사</button>') == len(codes), "주소마다 복사 단추가 하나씩"
    shown = _shown(box)
    for dev in ("고정 IP", "아웃바운드", "프록시", "릴레이", "SERVER_OUTBOUND_IP"):
        assert dev not in shown, dev
    # 주소를 하나도 모를 때: 복사 단추 없이 문의 길 하나.
    for k in ("MARKET_RELAY_IP", "MARKET_RELAY_URL", "SERVER_OUTBOUND_IP"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(mr, "relay_outbound_ip", lambda market="": "")
    monkeypatch.setattr(V, "_server_outbound_ip", lambda: "")
    none = _main(seller.get("/seller/markets/guide").get_data(as_text=True))
    assert 'data-role="copy-ip">복사</button>' not in none and not re.search(r"<code>\d{1,3}(?:\.\d{1,3}){3}</code>", none)
    assert none.count('data-role="allow-ip-ask">문의</a>') == 1
    for dev in ("고정 IP", "아웃바운드", "프록시", "릴레이", "SERVER_OUTBOUND_IP"):
        assert dev not in _shown(none), dev


# ── 47: 기본 지원 소싱처 표 ─────────────────────────────────────────────────────

def test_47_sources_table_is_cards_on_phone_and_speaks_plainly(seller):
    tpl = _t("guide_sources.html")
    assert 'gs-table table-cards' in tpl and 'cardcell-title">{{ s.label }}' in tpl and tpl.count("data-label=") >= 4
    html = seller.get("/seller/guide/sources")
    assert html.status_code == 200
    main = _main(html.get_data(as_text=True))
    table = main[main.index("gs-table"):]
    table = table[:table.index("</table>")]
    heads = [re.sub(r"<[^>]+>|\s+", " ", h).strip() for h in re.findall(r"<th[^>]*>(.*?)</th>", table, re.S)]
    assert heads == ["소싱처", "사이트 주소", "수집 버튼", "가져오는 정보", "비고"]
    shown = _shown(table)
    for dev in ("qoo10.*", "True", "False", "None", "tier", "adapter", "어댑터", "도메인"):
        assert dev not in shown, dev
    assert 'data-role="gs-where"' in table
    assert ".gs-table.table-cards > tbody > tr > td[data-label] { flex: 1 1 100%;" in BLOCK


# ── 48: 열 수 없는 화면 ────────────────────────────────────────────────────────

def test_48_forbidden_page_says_what_still_works_before_the_account_number(seller):
    r = seller.get("/seller/wholesale/tiers")
    assert r.status_code == 403
    main = _main(r.get_data(as_text=True))
    shown = _shown(main)
    assert "이 화면은 운영자와 함께 쓰는 계정만 볼 수 있어요. 내 상품과 주문은 메뉴에서 그대로 쓸 수 있어요." in shown
    assert ">홈으로<" in main and "대시보드로" not in shown
    more = main[main.index("<details class='fb-more'"):] if "<details class='fb-more'" in main else main[main.index('<details class="fb-more"'):]
    more = more[:more.index("</details>")]
    assert "<summary>자세히</summary>" in more and f"<strong>{SELLER[:8]}</strong>" in more
    assert SELLER[:8] not in main.replace(more, ""), "계정 번호가 접힌 곳 밖에 나왔다"
    for dev in ("403", "Forbidden", "ADMIN_USER_IDS", "FAMILY_EMAILS", "user_id"):
        assert dev not in shown, dev
    assert 'data-role="advanced-hidden-banner"' not in main, "막힌 화면에 「고급 기능 켜기」 띠가 겹쳤다"
    assert ".fb-more > summary { display: inline-flex; align-items: center; min-width: var(--touch-min); min-height: var(--touch-min);" in BLOCK   # 44px 정사각 이상


def test_48_json_answer_is_unchanged(seller):
    js = seller.get("/seller/messaging/log").get_json()
    assert js and js.get("hint", "").startswith("이 화면은 로그인 계정 번호로 판정해요")


# ── 49: 연결 키 화면 ───────────────────────────────────────────────────────────

def test_49_tokens_screen_has_plain_labels_one_intro_and_an_early_empty_note(seller):
    tpl = _t("personal_tokens.html")
    assert "'catalog.read': tx('올린 상품 보기')" in tpl and "'markets.write': tx('마켓에 올리기')" in tpl
    r = seller.get("/seller/me/tokens")
    assert r.status_code == 200
    main = _main(r.get_data(as_text=True))
    shown = _shown(main)
    for dev in ("카탈로그 조회", "서버", "API", "Bearer", "collect.write", "catalog.read", "markets.write", "해시", "JSON"):
        assert dev not in shown, dev
    assert "지금 발급하면 r2s@example.com 계정의 연결 키가 돼요" in shown
    note = main.index('data-role="no-keys"')
    assert "쓰는 연결 키가 없어요. ‘새 연결 키 발급’을 눌러 주세요." in shown
    first_card = main.index('class="op-card')
    assert note < first_card, "빈 상태 안내가 화면 아래로 밀렸다"


# ── 51: 업데이트 소식 ──────────────────────────────────────────────────────────

def test_51_changelog_is_current_and_shows_dates_not_version_chips(seller):
    from src.seller_console.changelog import get_changelog
    cl = get_changelog()
    dates = [e["date"] for e in cl]
    assert dates == sorted(dates, reverse=True) and dates[0] >= "2026-12-01"
    titles = {e["title"] for e in cl}
    assert {"영어 화면", "계정 삭제 요청", "아이폰으로 상품 담기"} <= titles
    for e in cl:
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", e["date"]) and 1 <= len(e["lines"]) <= 3
    # 나중에 채워 적은 소식은 「이번 업데이트」 띠를 띄우지 않는다 — 새 소식(표시 없는 항목)은 그대로 띄운다
    from datetime import date
    from src.seller_console import changelog as CL
    assert CL.banner_summary(today=date(2026, 12, 30)) == {}
    fresh = [{"version": "x1", "date": "2026-12-29", "title": "새 소식", "lines": ["한 줄"]}] + list(cl)
    try:
        saved, CL.CHANGELOG[:] = list(CL.CHANGELOG), fresh
        assert CL.banner_summary(today=date(2026, 12, 30)) == {"version": "x1", "title": "새 소식"}
    finally:
        CL.CHANGELOG[:] = saved
    tpl = _t("changelog.html")
    assert "{{ e.date }}" in tpl and "{{ e.version }}" not in tpl and "kgp-cl-date" not in tpl
    main = _main(seller.get("/seller/changelog").get_data(as_text=True))
    chips = re.findall(r'class="kgp-cl-badge[^"]*">\s*<i[^>]*></i>\s*([^<]+?)\s*<', main)
    assert chips and all(re.fullmatch(r"\d{4}-\d{2}-\d{2}", c) for c in chips), chips
    assert not re.search(r">\s*v\d{2,}\s*<", main)


# ── 52: 소개 화면의 주황 단추는 하나 ───────────────────────────────────────────────

def test_52_about_has_one_primary_action(seller):
    main = _main(seller.get("/seller/about").get_data(as_text=True))
    assert len(re.findall(r'class="[^"]*\bbtn-cta\b', main)) == 1
    assert "홈으로" in _shown(main) and "대시보드로" not in _shown(main)


# ── 53: 계정 삭제 ──────────────────────────────────────────────────────────────

def test_53_delete_button_is_not_the_save_colour_and_terms_sit_beside_it(seller):
    r = seller.get("/seller/me/delete")
    assert r.status_code == 200
    main = _main(r.get_data(as_text=True))
    step2 = main[main.index('data-role="ad-step2"'):]
    step2 = step2[:step2.index("</section>")]
    assert 'data-role="ad-terms">요청하면 7일 안에 지워요. 그 전에 다시 로그인하면 거둘 수 있어요.</p>' in step2
    word = re.search(r"확인 칸에 <strong>(.*?)</strong>", step2).group(1)
    assert f'placeholder="{word}"' in step2
    btn = re.search(r"<button[^>]*btn-danger-line[^>]*>", step2)
    assert btn and "btn-cta" not in btn.group(0) and "btn-primary" not in btn.group(0)
    assert "btn-cta" not in step2
    assert ".btn-danger-line { background: transparent; border-color: var(--danger); color: var(--danger);" in BLOCK
    assert ".btn-danger-line:hover, .btn-danger-line:focus-visible { background: var(--danger);" in BLOCK
    assert ".btn-danger-line:disabled { background: transparent; border-color: var(--border); color: var(--text-muted); }" in BLOCK   # 글자를 흐리지 않는다


# ── 54: 한 화면에 두 언어가 섞이지 않는다 ───────────────────────────────────────────
# 01-01: 주문 화면이 영어 화면으로 등록됐다 — 한국어 모드는 한국어만, 영어 모드는 영어만 보인다.

def test_54_orders_screen_keeps_one_language(seller):
    seller.set_cookie("kgp_lang", "ko")
    shown = _shown(_main(seller.get("/seller/orders").get_data(as_text=True)))
    for leak in ("Download order list", "More filters", "Export CSV"):
        assert leak not in shown, leak
    assert "주문 목록 내려받기" in shown and "주문 관리" in shown
    seller.set_cookie("kgp_lang", "en")
    shown = _shown(_main(seller.get("/seller/orders").get_data(as_text=True)))
    assert "Download order list" in shown and "More filters" in shown
    for leak in ("주문 목록 내려받기", "주문 관리", "상세 조건"):
        assert leak not in shown, leak
    tpl = _t("orders.html")
    assert "{% set _olang = current_lang if screen_en else 'ko' %}" in tpl
    assert not re.search(r"\{\{ t\('orders\.[a-z_.]+'\) \}\}", tpl), "언어를 넘기지 않은 t()가 남았다"


# ── 55: 누르는 자리 44px ───────────────────────────────────────────────────────

def test_55_me_switch_and_checkboxes_use_the_tap_row():
    tpl = _t("me.html")
    assert 'class="form-check form-switch ac-switch check-row"' in tpl
    assert '`<label class="check-row form-check-inline gap-2 me-3 mb-0"><input type="checkbox" class="form-check-input" data-imgko-src=' in tpl
    row = re.search(r"(?:^|\})\s*\.check-row\s*\{([^}]*)\}", CSS, re.M)
    assert row and "min-height: var(--touch-min)" in row.group(1)


# ── 56: 쓰이지 않는 「남은 충전량」 ───────────────────────────────────────────────

def test_56_unused_balance_is_not_shown_and_cancel_line_needs_real_payments(seller, monkeypatch):
    from src.seller_console import billing_store
    monkeypatch.setattr(billing_store, "get_account", lambda sid: {"plan": "free", "token_balance": 17})
    me = _shown(_main(seller.get("/seller/me").get_data(as_text=True)))
    bill_html = seller.get("/seller/billing").get_data(as_text=True)
    bill = _shown(_main(bill_html))
    for page in (me, bill):
        assert "충전" not in page, "쓰이지 않는 충전량이 보인다"
    assert "<title>" in bill_html and "충전" not in bill_html.split("<title>", 1)[1].split("</title>", 1)[0]
    assert "balance-link" not in _t("me.html")
    tpl = _t("billing.html")
    i = tpl.index("구독은 언제든 해지할 수 있어요.")
    assert "{% if pay_ready %}" in tpl[max(0, i - 200):i]
    if "구독은 언제든 해지할 수 있어요." in bill:          # 결제가 실제로 열려 있을 때만 나오는 문장
        assert 'data-role="pay-' in bill_html or "결제" in bill


# ── 57: 운영 현황의 마켓 신호 ─────────────────────────────────────────────────────

def test_57_market_signal_has_words_and_an_empty_state():
    tpl = _t("diagnostics_home.html")
    assert 'data-role="diag-no-accounts">아직 연결한 마켓이 없어요. 마켓을 연결하면 여기에 상태가 보여요.</div>' in tpl
    assert '<span class="op-sig-st" data-role="sig-state">' in tpl
    for word in ("연결됨", "확인 못 함", "연결 안 됨", "연결 오류", "확인 중"):
        assert word in tpl, word
    assert ".op-sig-st { color: var(--text-muted); font-size: var(--caption); }" in BLOCK
    assert ".op-sig-item.is-err .op-sig-st { color: var(--danger); }" in BLOCK


def test_57_diagnostics_renders_for_owner_with_state_words(monkeypatch):
    from src.order_webhook import app  # noqa: F401
    from src.seller_console import views
    monkeypatch.setenv("ADMIN_EMAILS", "owner@example.com")
    monkeypatch.setenv("ADMIN_USER_IDS", "owner-1")
    monkeypatch.setattr(views, "_AUTH_ENABLED", True)
    from tests.test_z7_orders_scope import _client
    r = _client("owner-1", "owner@example.com", role="admin").get("/seller/diagnostics")
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert 'data-role="diag-no-accounts"' in html or 'data-role="sig-state"' in html


# ── 새 CSS 묶음의 금지 목록 ──────────────────────────────────────────────────────

def test_new_css_block_follows_the_house_rules():
    for bad in ("border-radius: 50%", "clip-path", "polygon(", "var(--line)", "tabular-nums", "!important", "position: fixed", "transition"):
        assert bad not in BLOCK, bad
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", BLOCK), "토큰 밖의 색"
    for cls in ("fb-more", "btn-danger-line", "op-sig-st"):
        assert "." + cls in BLOCK
