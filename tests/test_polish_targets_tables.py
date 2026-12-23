"""다섯 폭 점검 마무리 — 문장 밖 글자 링크의 누름 자리, 옆으로만 밀리던 표(템플릿 · CSS만 읽는다)."""
from __future__ import annotations

import re
from pathlib import Path

TPL = Path("src/seller_console/templates")
CSS = re.sub(r"/\*.*?\*/", "", Path("src/static/app.css").read_text(encoding="utf-8"), flags=re.S)


def _t(name: str) -> str:
    return (TPL / name).read_text(encoding="utf-8")


def _rule(sel: str) -> str:
    return CSS.split(sel + " {", 1)[1].split("}", 1)[0]


def test_standalone_text_links_get_a_44px_row_without_moving():
    r = _rule(".kgp-tap")
    assert "min-height: var(--touch-min)" in r and "margin-block: calc((1lh - var(--touch-min)) / 2)" in r
    # flex로 세우면 아이콘 뒤 빈칸이 사라져 글자가 당겨진다 · 뒤에 오는 줄이 44px 상자를 덮지 않게 한 층 올린다
    assert "display: inline-block" in r and "flex" not in r and "padding-block: calc((var(--touch-min) - 1lh) / 2)" in r
    assert "position: relative; z-index: 1;" in r
    for name, n in (("sourcing_monitor.html", 1), ("bookmarklet.html", 1), ("mobile_home.html", 1), ("onboarding_wizard.html", 1),
                    ("guide_business.html", 2), ("admin_relist.html", 2), ("ai_listing_create.html", 1)):
        assert len(re.findall(r'class="(?:[^"]* )?kgp-tap"', _t(name))) == n, name
    # 좁은 폰에서 두 줄로 접히는 링크 한 쌍은 44px 간격으로 한 줄에 하나씩 선다(가운뎃점은 접힐 때만 숨긴다)
    g = _t("guide_business.html")
    assert 'class="small mb-1 kgp-tap-pair"' in g and '<span class="kgp-tap-sep"> · </span>' in g
    narrow = CSS.split("@media (max-width: 374.98px) {\n  .kgp-tap-pair {", 1)[1].split("\n}", 1)[0]
    assert "flex-direction: column" in narrow and "gap: calc(var(--touch-min) - 1lh)" in narrow
    assert ".kgp-tap-pair > .kgp-tap-sep { display: none; }" in narrow
    s = _t("market_settings.html")
    assert s.count('<nav class="kgp-tap-list small"') == 1 and 'data-role="naver-notice-link"' in s
    assert "min-height: var(--touch-min)" in _rule(".kgp-tap-list > a")


def test_narrow_buttons_grow_only_their_hit_area_and_the_icon_button_has_a_name():
    assert "width: max(100%, var(--touch-min))" in _rule(".kgp-hit-x::after")
    assert "min-width" not in _rule(".kgp-hit-x")
    assert "kgp-hit-x" in _t("market_settings.html")
    w = _t("word_rules.html")
    assert 'class="btn btn-ghost btn-sm kgp-hit-x" aria-label="이 줄 지우기"' in w and '<i class="bi bi-x-lg" aria-hidden="true">' in w


def test_market_chip_hit_areas_do_not_overlap_and_chips_keep_their_size():
    assert "width: calc(100% + 2px + var(--mk-gap))" in CSS
    assert ".ch-page .ch-row .mk-badges { --mk-gap: calc(var(--touch-min) - 2rem); gap: var(--mk-gap); }" in CSS   # 폭이 아니라 틈으로 벌린다
    assert ".ch-page .ch-row .mk-badges:has(> :nth-child(6)) { --mk-gap: var(--space-1); }" in CSS   # 여섯 이상은 한 줄을 지킨다
    # 틈 값(--mk-gap)은 묶음 안에서만 산다 — 묶음 밖 「…남음」 링크까지 걸면 누름 자리 폭이 0이 된다
    assert ".ch-page .ch-row .mk-badges > .mk-chip::after { left: -1px; width: calc(100% + 2px + var(--mk-gap));" in CSS
    assert "a.mk-chip::after { left: -1px" not in CSS
    h = _t("collect_history_rows.html")
    assert h.index('class="mk-chip mk-chip-left"') > h.index("{% endfor %}\n    </div>", h.index('class="mk-chips mk-badges"'))   # 링크는 묶음 밖
    # 320px 폰은 다섯 개부터 좁힌다
    assert "@media (max-width: 359.98px) { .ch-page .ch-row .mk-badges:has(> :nth-child(5)):not(:has(> :nth-child(6))) { --mk-gap: var(--space-2); } }" in CSS


def test_order_checkbox_label_sits_above_the_next_cell():
    assert ".od-page .od-chk { position: relative; z-index: 1; }" in CSS


def test_tables_that_only_scrolled_sideways_use_the_card_grammar():
    assert "table-cards table-cards-lg pc-swiss-table" in _t("order_status_list.html")
    assert "table-cards table-cards-lg pc-swiss-table" in _t("listing_history.html")
    assert "table-cards table-cards-md pc-swiss-table" in _t("catalog.html")
    for cls, media in (("md", "@media (min-width: 768px) and (max-width: 991.98px)"), ("lg", "@media (min-width: 768px) and (max-width: 1199.98px)")):
        block = CSS.split(media + " {\n  .table-responsive:has(> table.table-cards-" + cls + ")", 1)[1].split("\n}", 1)[0]
        assert f"table.table-cards-{cls} > thead {{ display: none; }}" in block
        assert "content: attr(data-label)" in block and "order: -1; grid-column: 1 / -1;" in block
    p = _t("pccc.html")
    assert 'class="table table-hover mb-0 table-cards pccc-table"' in p
    for label in ("이름", "통관고유부호", "연락처", "메모", "등록"):
        assert f'data-label="{label}"' in p
    assert 'table.table-cards.pccc-table > tbody > tr > td[data-label="연락처"] { flex-basis: 100%; }' in CSS   # 번호가 가운데서 끊기지 않게 한 줄
    assert 'class="cardcell-actions"><button class="btn btn-ghost" onclick="delPccc(' in p   # 삭제는 카드에서도 닿는다


def test_market_guide_head_wraps_so_the_button_gets_its_own_line():
    assert 'class="op-card-head mg-head"' in _t("markets_guide.html")
    assert "flex-wrap: wrap" in _rule(".mg-head") and "white-space: nowrap" in _rule(".mg-head > .btn")
