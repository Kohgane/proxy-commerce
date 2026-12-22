"""장부 · 정산 화면 다시 그리기(2026-12-23) — 새 배치가 지키는 약속.

숫자와 계산은 그대로다(tests/test_settlement_ledger.py · test_fin_ordersui_monthly.py 가 본다).
여기서는 배치만 본다: 상자 대신 숫자 띠, 채운 주황 버튼 없음, 확인할 주문으로 가는 길 하나,
그리고 `st-` 클래스가 전부 app.css 에 집이 있는지(공용 계약은 이 접두사를 아직 모른다).
"""
import re
from pathlib import Path

TPL = Path("src/seller_console/templates/settlement.html").read_text(encoding="utf-8")
CSS = Path("src/static/app.css").read_text(encoding="utf-8")
BLOCK = CSS[CSS.index("장부 · 정산 화면"):]


def test_every_st_class_has_a_css_home():
    used = set()
    for attr in re.findall(r'class="([^"]*)"', TPL):
        used |= {c for c in re.sub(r"{%.*?%}|{{.*?}}", " ", attr).split() if c.startswith("st-")}
    assert used, "st- 클래스를 하나도 못 찾았다 — 템플릿이 바뀌었나"
    homeless = sorted(c for c in used if not re.search(r"\." + re.escape(c) + r"(?![\w-])", BLOCK))
    assert not homeless, f"CSS 규칙이 없는 클래스: {homeless}"


def test_no_boxes_no_inline_style_no_filled_button():
    assert "style=" not in TPL
    for gone in ("console-kpi-card", "op-card", "shadow-sm", "btn-primary", "btn-gold", "pc-badge", "pc-status", "table-hover"):
        assert gone not in TPL, f"걷어낸 것이 돌아왔다: {gone}"
    assert "<script" not in TPL


def test_missing_info_cell_points_at_the_rows_to_fix():
    assert 'href="#st-need"' in TPL and 'id="st-need"' in TPL
    # 행마다 그 주문을 고치는 자리로 가는 링크는 그대로다(마켓 + 주문번호 검색).
    assert "url_for('seller_console.orders', marketplace=r.marketplace, search=r.order_id)" in TPL
    assert "title=" not in TPL, "빠진 이유는 보이는 글자로 — 손가락으로는 title 을 못 읽는다"


def test_month_form_and_exports_keep_working():
    assert 'method="get"' in TPL and 'type="month"' in TPL and 'name="month"' in TPL
    assert '<label class="st-month-label" for="stMonth">' in TPL and 'id="stMonth"' in TPL
    for href in ("/seller/settlement/export.csv?month={{ month }}", "/seller/settlement/export.xlsx?month={{ month }}",
                 "/seller/analytics", "/seller/margin"):
        assert f'href="{href}"' in TPL


def test_block_obeys_the_css_contract():
    body = re.sub(r"/\*.*?\*/", "", BLOCK, flags=re.S)
    for banned in ("tabular-nums", "text-overflow: ellipsis", "border-radius: 50%", "clip-path", "polygon(", "var(--line)", "position: fixed", "position: sticky"):
        assert banned not in body, banned
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", BLOCK)
    assert "prefers-reduced-motion: no-preference" in body and ":focus-visible" in body
    assert "transition" not in body.split("@media (prefers-reduced-motion: no-preference)")[0]


def test_page_renders_rows_in_two_groups(monkeypatch):
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "0")
    from src.order_webhook import app
    html = app.test_client().get("/seller/settlement").get_data(as_text=True)
    assert 'class="st-strip"' in html and "예상 순이익 합계" in html and "정보 미입력" in html
