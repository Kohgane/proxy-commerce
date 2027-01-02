"""tests/test_round6_gate_1231.py — 6차 최종 점검에서 화면 사진을 보고 고친 자리들.

- 고급 기능 안내 줄이 요금표와 어긋나는 말을 하지 않는다
- 주문 빈 화면이 「자동으로 쌓인다」를 자동 불러오기가 도는 때에만 말한다
- 번역 실패 표시(「[번역 검수 필요]」)가 손님에게 가는 답변 글에 섞이지 않는다
- 문의 배지에 계정 키가 그대로 나오지 않고, 숫자에 뜻 없는 소수 0이 붙지 않는다
- 마켓 현황 빈 화면에 「마켓 연결하기」가 있고, 없는 숫자를 누르라고 하지 않는다
- 새로 쓴 클래스마다 규칙이 있다

화면은 실제로 그려서 보고(Flask 테스트 클라이언트), 통신은 하지 않는다.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TPL = ROOT / "src" / "seller_console" / "templates"
MARK = "[번역 검수 필요]"


def _t(name):
    return (TPL / name).read_text(encoding="utf-8")


def _css():
    return (ROOT / "src" / "static" / "app.css").read_text(encoding="utf-8")


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("CS_FAQ_FALLBACK_PATH", str(tmp_path / "cs_faq.jsonl"))
    monkeypatch.setenv("CS_INBOX_FALLBACK_PATH", str(tmp_path / "cs_inbox.jsonl"))
    monkeypatch.setenv("CS_QUALITY_FALLBACK_PATH", str(tmp_path / "cs_quality.jsonl"))
    from src.order_webhook import app as flask_app
    return flask_app


def _jinja(app, source, **ctx):
    with app.test_request_context("/seller/cs/inbox"):
        return app.jinja_env.from_string(source).render(**ctx)


# ── 1. 고급 기능 안내 줄 ─────────────────────────────────────────────────────
def test_advanced_banner_makes_no_plan_claim():
    base = _t("_base.html")
    line = base.split('data-role="advanced-hidden-banner"', 1)[1].split("</div>", 1)[0]
    assert "고급 기능 켜기" in line and "Advanced features" in line
    for word in ("Plus", "Pro", "요금제"):                       # 요금표는 소싱 모니터링을 Pro에만 적는다 — 여기서 다른 말을 하지 않는다
        assert word not in line, word


# ── 2. 주문 빈 화면 ─────────────────────────────────────────────────────────
def test_orders_empty_state_promises_auto_only_when_auto_runs(app):
    tpl = _t("orders.html")
    block = tpl.split('data-role="orders-empty-how">', 1)[1].split("</div>", 1)[0]
    on = _jinja(app, block, own_auto_status="enabled")
    off = _jinja(app, block, own_auto_status="disabled")
    assert "자동으로 여기에 쌓이고" in on
    assert "자동으로" not in off and "「지금 동기화」를 누르면 새 주문을 여기로 가져와요." in off
    assert "아직 주문이 없어요." in tpl and "없습니다." not in tpl.split('data-role="orders-empty-how"', 1)[0][-400:]
    assert 'class="text-muted d-block mt-2" data-order-last-sync' in tpl      # 큰 제목 글자에 붙지 않게 줄을 띄운다


# ── 3. 번역 실패 표시 ────────────────────────────────────────────────────────
def test_translate_marker_never_reaches_the_reply_box():
    for name in ("cs_inbox.html", "cs_mobile.html"):
        tpl = _t(name)
        box = re.search(r"<textarea[^>]*name=\"final_reply\"[^>]*>(.*?)</textarea>", tpl, re.S).group(1)
        assert "replace('" + MARK + "', '')" in box, name
        assert 'data-role="cs-translate-note"' in tpl, name


def test_reply_box_render_drops_marker_and_says_so(app):
    box = re.search(r"\{% set _reply = .*?cs-translate-note.*?\{% endif %\}", _t("cs_inbox.html"), re.S).group(0)

    class Row:
        final_reply = ""
        suggested_reply = "내일 출고돼요.\n\n" + MARK
        done = False
    html = _jinja(app, box, selected=Row)
    area = re.search(r"<textarea[^>]*>(.*?)</textarea>", html, re.S).group(1)
    assert area == "내일 출고돼요." and MARK not in html.replace("replace", "")
    assert "손님이 쓰는 말로 고친 뒤 보내 주세요." in html
    Row.suggested_reply = "Ships tomorrow."
    assert "cs-translate-note" not in _jinja(app, box, selected=Row)


def test_send_route_strips_marker_before_sending(app, monkeypatch):
    from src.cs_bot.inbox_store import CSMessage, InboxStore
    InboxStore().upsert(CSMessage(
        message_id="email:gate:1", channel="email", direction="in", customer_id="c1", customer_name="손님",
        body="When will it arrive?", status="open", suggested_reply="", final_reply="",
        received_at="2026-12-30T01:00:00+00:00"))
    owner = app.test_client()
    if owner.get("/seller/cs/inbox").status_code != 200:
        pytest.skip("문의함을 열 수 없는 설정")
    r = owner.post("/seller/cs/inbox/respond", data={"message_id": "email:gate:1", "action": "hold",
                                                     "final_reply": "내일 출고돼요.\n\n" + MARK})
    assert r.status_code == 302
    row = InboxStore().get("email:gate:1")
    assert row is not None and MARK not in (row.final_reply or "") and (row.final_reply or "").startswith("내일 출고돼요.")


# ── 4. 계정 이름 · 숫자 ──────────────────────────────────────────────────────
def test_unknown_store_key_is_not_shown_as_a_name(monkeypatch):
    from src.cs_bot import channels
    from src.seller_console import smartstore_routing as routing
    monkeypatch.setattr(routing, "rules", lambda: {"stores": {"chezgoga": {"label": "셰고가"}}})
    assert channels.account_label("naver_qa", "chezgoga") == "셰고가"
    assert channels.account_label("naver_qa", "some_raw_key") == ""
    assert channels.channel_label("line") == "라인 메시지" and channels.channel_label("line_notify") == "라인 알림"
    inbox = _t("cs_inbox.html")
    assert "{% if _acct %} · {{ trl(_acct) }}{% endif %}" in inbox and "{% if _sel_acct %} · {{ trl(_sel_acct) }}{% endif %}" in inbox


@pytest.mark.parametrize("value, shown", [(5.0, "5"), (0.0, "0"), (50.0, "50"), (12.5, "12.5"), (100.0, "100"), (0.04, "0")])
def test_numbers_drop_pointless_decimal_zero(app, value, shown):
    for name in ("cs_stats.html", "cs_quality.html", "cs_inbox.html"):
        macro = re.search(r"\{% macro n1\(v\) %\}.*?\{% endmacro %\}", _t(name), re.S).group(0)
        assert _jinja(app, macro + "{{ n1(x) }}", x=value) == shown, name


def test_inbox_meta_line_has_no_bare_placeholder(app):
    line = re.search(r"\{% if selected.order_no or selected.sla_deadline %\}.*?\{% endif %\}</div>\{% endif %\}", _t("cs_inbox.html"), re.S).group(0)

    class Row:
        order_no = ""
        sla_deadline = ""
    assert _jinja(app, line, selected=Row).strip() == ""
    Row.order_no = "A-1"
    out = _jinja(app, line, selected=Row)
    assert "주문번호: A-1" in out and "답변 기한" not in out and " · " not in out and ": -" not in out


def test_phone_inbox_shows_the_whole_question():
    tpl = _t("cs_mobile.html")
    assert '<p class="mb-2 small text-break"{{ ko_data(msg.body) }}>{{ msg.body }}</p>' in tpl and "text-truncate\">{{ msg.body" not in tpl


# ── 5. 마켓 현황 · 상품 목록 빈 화면 ───────────────────────────────────────────
def test_markets_empty_state_offers_connect_and_no_number_hint(app):
    c = app.test_client()
    with c.session_transaction() as s:
        s["user_id"], s["user_role"] = "gate-seller-1", "seller"
    page = c.get("/seller/markets?lang=ko")
    if page.status_code != 200:
        pytest.skip("마켓 현황을 열 수 없는 설정")
    html = page.get_data(as_text=True)
    lead = html.split('id="mkLeadTitle"', 1)[1].split("</section>", 1)[0]
    if "mk-stores" in lead:
        pytest.skip("등록 현황이 있는 계정")
    assert "숫자를 누르면" not in lead
    assert re.search(r'<a href="/seller/markets/connect" class="btn btn-primary btn-sm mt-3" data-role="mk-empty-connect">마켓 연결하기</a>', lead)


def test_catalog_empty_list_has_no_footer_line_or_blank_band():
    tpl = _t("catalog.html")
    assert '<div class="op-card-foot justify-content-center{% if total == 0 %} d-none{% endif %}">' in tpl
    assert '<div class="op-card-body ct-fold-body">' in tpl
    css = _css()
    assert ".ct-fold-body { padding: 0; }" in css and ".ct-fold-body > .op-filter { padding: var(--space-5); }" in css


# ── 6. 소싱처 변동 · 마켓 연결 · 가이드 ────────────────────────────────────────
def test_monitor_controls_do_not_break_words_and_failure_is_not_blamed_on_internet():
    tpl = _t("sourcing_monitor.html")
    assert 'class="d-flex flex-wrap gap-2 align-items-center"' in tpl and "check-row mon-auto" in tpl
    assert tpl.count("btn-sm text-nowrap") >= 2
    assert "renderCheckFailed(changeTd, !answered);" in tpl and "answered = true;" in tpl
    assert "failed: '확인하지 못했어요. 잠시 후 다시 눌러 주세요.'" in tpl
    css = _css()
    assert ".mon-auto > .form-check-label { display: inline-flex; align-items: center; min-height: var(--touch-min); white-space: nowrap; }" in css
    assert '.pc-badge[data-role="mon-todo"] {' in css


def test_single_market_page_hides_the_one_item_picker(app):
    c = app.test_client()
    with c.session_transaction() as s:
        s["user_id"], s["user_role"] = "gate-seller-2", "seller"
    one = c.get("/seller/markets/connect/shopify?lang=ko")
    many = c.get("/seller/markets/connect?lang=ko")
    if one.status_code != 200 or many.status_code != 200:
        pytest.skip("마켓 연결 화면을 열 수 없는 설정")
    one, many = one.get_data(as_text=True), many.get_data(as_text=True)
    assert re.search(r'<div class="mc-wrap mc-wrap-one">\s*<!--[^>]*-->\s*<div class="mc-nav" id="mcStepper"[^>]* hidden>', one)
    assert '<div class="mc-wrap">' in many and not re.search(r'id="mcStepper"[^>]* hidden>', many)
    css = _css()
    for rule in (".mc-nav[hidden] { display: none; }", ".mc-wrap-one { grid-template-columns: minmax(0, 1fr); }",
                 ".mc-sub em { font-style: normal; }", ".mc-kv > .mc-empty-hint { grid-column: 1 / -1; }",
                 ".mc-nav .mc-nav-head > span { display: block;"):
        assert rule in css, rule


def test_guide_heading_is_ours_and_planned_markets_are_marked():
    tpl = _t("markets_guide.html")
    assert "한국 마켓은 허용 주소 등록이 필요할 수 있어요" in tpl and "한국 마켓은 ‘API" not in tpl
    assert "{{ g.label }}{% if g.status == 'planned' %} (준비 중){% endif %}</a>" in tpl
    assert '<p class="ch-lede mb-0">' in tpl
    assert ".guide-stepper { display: flex; flex-wrap: wrap; align-items: stretch; gap: var(--space-4) 0; }" in _css()


def test_phone_shortcut_answer_no_longer_points_sellers_at_the_admin_page():
    # 「링크 진단」은 관리자 전용(판매자는 403)이다 — 단축어 응답 자리의 템플릿·문서가 아니라 화면 쪽 약속만 본다.
    for name in ("collect_share_result.html", "_m5_flow.html", "_share_auto.html"):
        assert "/seller/collect/link-diag" not in _t(name), name


def test_new_classes_have_rules():
    css = _css()
    for cls in ("mon-auto", "ct-fold-body", "mc-wrap-one", "mc-sub", "faq-q"):
        assert re.search(r"\." + cls + r"\b[^{]*\{", css), cls
