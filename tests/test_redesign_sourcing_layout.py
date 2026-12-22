"""tests/test_redesign_sourcing_layout.py — AI 소싱·등록 화면 개편(2026-12-23)의 배치 계약.

들어오면 「무슨 상품을 팔까요?」가 먼저고, 결과는 한 줄씩, 가끔 쓰는 것(내 소싱처 · 주소 수집 · 쓰는 법)은
접어 둔 줄이다. 로직은 그대로라 여기서는 **배치와 문법**만 못 박는다.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

TPL = Path("src/seller_console/templates/sourcing.html")
CSS = Path("src/static/app.css")
MARK = "AI 소싱·등록 화면 —"


def _body() -> str:
    return re.sub(r"\{#.*?#\}|<!--.*?-->", "", TPL.read_text(encoding="utf-8"), flags=re.S)


def _block() -> str:
    """이 화면의 CSS 구획만, 주석은 뺀다(설명문이 계약을 통과시키면 안 된다)."""
    css = CSS.read_text(encoding="utf-8")
    assert css.count(MARK) == 1, "소싱 화면 CSS 구획 표식이 하나가 아니다"
    return re.sub(r"/\*.*?\*/", "", "/*" + css.split(MARK, 1)[1], flags=re.S)


@pytest.fixture
def client():
    os.environ["SELLER_CONSOLE_AUTH"] = "0"
    from src.order_webhook import app
    with app.test_client() as c:
        yield c


def test_every_new_class_has_a_rule():
    used = {t for attr in re.findall(r'class="([^"]*)"', TPL.read_text(encoding="utf-8"))
            for t in attr.split() if t.startswith("sh-")}
    defined = set(re.findall(r"\.(sh-[\w-]+)", _block()))
    assert len(used) > 40
    assert not used - defined, f"규칙 없는 이름: {sorted(used - defined)}"


def test_new_block_keeps_the_css_contract():
    block = _block()
    for banned in ("border-radius: 50%", "clip-path", "polygon(", "tabular-nums", "!important"):
        assert banned not in block, f"금지 선언: {banned}"
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", block), "색을 토큰이 아니라 값으로 적었다"
    assert "var(--line)" not in block, "--line은 줄 높이다. 가는 줄은 var(--border)"
    assert "prefers-reduced-motion: no-preference" in block
    outside = block.split("@media (prefers-reduced-motion: no-preference)")[0]
    assert "transition" not in outside, "움직임 줄이기 설정 밖에 전환이 있다"


def test_page_title_is_a_serif_h1_in_the_standard_size():
    b = _body()
    assert b.count("<h1") == 1 and '<h1 class="h4 mb-0 fw-bold">' in b
    assert ".sh-page .ch-head .h4 { font-size: clamp(2rem, 3vw, 3rem); }" in _block()


def test_search_is_the_hero_with_the_only_orange_button():
    b = _body()
    hero = b[b.index('<form class="sh-hero"'):b.index("</form>")]
    assert 'action="/seller/sourcing"' in hero and 'method="get"' in hero
    assert 'name="keyword"' in hero and 'for="keywordInput"' in hero and "무슨 상품을 팔까요?" in hero
    assert "btn-cta" in hero and b.count("btn-cta") == 1
    markup = b.split("{% block extra_js %}")[0]
    assert "btn-primary" not in markup, "채운 청록 버튼이 주황 옆에서 강조를 나눠 가진다"


def test_secondary_things_are_folded_and_reachable():
    b = _body()
    assert b.count('<details class="sh-fold"') == 3
    for name in ("내 소싱처", "상품 주소로 바로 수집", "이 화면 쓰는 법"):
        assert f'<strong class="sh-fold-t">{name}</strong>' in b
    # 주소 수집은 「상품 수집」 화면과 같은 일이다 — 그 화면으로 가는 길을 함께 둔다.
    assert 'href="/seller/manual-collect"' in b and 'href="/seller/extension"' in b and 'href="/seller/bookmarklet"' in b
    # `?url=`로 들어오면 자동 수집이 시작되므로 그때는 펼쳐서 보여 준다. 등록·삭제 직후(안내가 있을 때)도 같다.
    assert '<details class="sh-fold" id="shQuick"{% if collect_url %} open{% endif %}>' in b
    assert '<details class="sh-fold" id="shSources"{% if notice %} open{% endif %}>' in b
    # 옆 메뉴 「소싱처 등록」은 #registryDomainInput으로 들어온다 — 접힌 줄을 펼쳐 주는 훅이 있어야 닿는다.
    js = TPL.read_text(encoding="utf-8").split("{% block extra_js %}")[1]
    assert "closest('details.sh-fold')" in js and "hashchange" in js


def test_no_jargon_or_glyph_only_buttons():
    raw = TPL.read_text(encoding="utf-8")
    for bad in ("collector:", "{{ adapter }}", "OG/JSON-LD", "'↺'", "'…'", ">open<", ">partial<", ">restricted "):
        assert bad not in raw, f"사용자에게 보이는 내부 용어·기호: {bad}"
    assert 'style="' not in _body().split("{% block extra_js %}")[0].replace("this.style.display='none'", "")


def test_empty_screen_tells_what_to_do(client):
    html = client.get("/seller/sourcing").get_data(as_text=True)
    assert "아직 보여 드릴 추천이 없어요." in html
    assert "위 칸에 팔고 싶은 상품 이름을 적고" in html
    assert "데이터 없음" not in html, "키워드도 없는데 빈 숫자 칸을 그렸다"
    assert html.count("<details class=\"sh-fold\"") == 3 and "sh-fold\" id=\"shSources\" open" not in html


def test_fold_opens_when_there_is_something_to_show(client):
    html = client.get("/seller/sourcing?url=https://example.com/p/1").get_data(as_text=True)
    assert '<details class="sh-fold" id="shQuick" open>' in html
    html = client.get("/seller/sourcing?notice=소싱처로+저장했습니다.").get_data(as_text=True)
    assert '<details class="sh-fold" id="shSources" open>' in html and "소싱처로 저장했습니다." in html
