"""정산 폰 행 · 주문 없는 달 · 상품 수집 문장 안 링크 · 소싱처 칩 아이콘(큐텐 404) 회귀 시험."""
import pathlib
import re

CSS = pathlib.Path("src/static/app.css").read_text(encoding="utf-8")
ST = pathlib.Path("src/seller_console/templates/settlement.html").read_text(encoding="utf-8")
MC = pathlib.Path("src/seller_console/templates/manual_collect.html").read_text(encoding="utf-8")


def _fav_client(monkeypatch, status, content=b""):
    from src.order_webhook import app
    from src.seller_console import views as V
    calls = []

    class _R:
        pass
    _R.status_code, _R.content = status, content
    import requests
    monkeypatch.setattr(requests, "get", lambda url, params=None, timeout=None: calls.append(params) or _R())
    monkeypatch.setattr(V, "_FAV_CACHE", {})
    return app.test_client(), calls


def test_chip_icon_never_404_for_a_real_domain(monkeypatch):
    c, calls = _fav_client(monkeypatch, 404)
    r = c.get("/seller/fav/qoo10.com.png")
    assert r.status_code == 200 and r.mimetype == "image/svg+xml" and b"<svg" in r.data
    token = re.search(r"--text-muted:\s*(#[0-9A-Fa-f]+);", CSS).group(1)                # 선 색은 토큰 값을 읽어 쓴다
    assert ('stroke="%s"' % token).encode() in r.data and r.data.count(b"#") == 1
    assert calls[0]["domain"] == "qoo10.jp"                      # 아이콘만 다른 주소에서 찾는다
    assert c.get("/seller/fav/qoo10.com.png").status_code == 200 and len(calls) == 1     # 「없음」도 기억
    assert c.get("/seller/fav/not a domain.png").status_code == 404                      # 도메인 모양이 아니면 그대로 404


def test_chip_icon_network_failure_is_empty_not_404_and_retries(monkeypatch):
    from src.order_webhook import app
    from src.seller_console import views as V
    import requests
    n = []

    def boom(url, params=None, timeout=None):
        n.append(1)
        raise requests.ConnectionError("막힘")
    monkeypatch.setattr(requests, "get", boom)
    monkeypatch.setattr(V, "_FAV_CACHE", {})
    c = app.test_client()
    r = c.get("/seller/fav/taobao.com.png")                      # 못 닿으면 그림 없이 204 — 칩은 이름만(모두 같은 그림이 되지 않는다)
    assert r.status_code == 204 and r.data == b""
    assert c.get("/seller/fav/taobao.com.png").status_code == 204 and len(n) == 2        # 실패는 기억하지 않는다
    assert "onerror=\"this.style.display='none'\"" in MC         # 그림이 없으면 칩에서 자리를 접는다


def test_settlement_hold_row_flows_reason_and_link_on_phone():
    phone = CSS[CSS.index("/* 확인을 기다리는 주문"):]
    assert "tr.st-hold > td.st-fix { display: block; }" in phone[:400]
    assert "{{ r.reason }} · 확인될 때까지 합계에서 빼 두었습니다." in ST   # 이유는 줄이지 않는다


def test_settlement_empty_month_has_fact_line_and_one_rule():
    assert '<span class="st-empty-t">{{ month_say }}에는 합계에 넣을 주문이 없습니다.</span>' in ST
    assert ".st-empty-t {" in CSS
    rule = re.search(r"\n\.st-empty \{[^}]*\}", CSS).group(0)
    assert "border-top" in rule and "border-block" not in rule
    assert "max-width" not in rule and "padding-right: max(0%, calc(100% - 46rem))" in rule   # 줄은 끝까지, 글줄만 46rem
    assert "text-wrap: balance" in re.search(r"\n\.st-empty-t \{[^}]*\}", CSS).group(0)     # 320에서 한 낱말만 떨어지지 않게


def test_collect_inline_links_get_touch_area_and_one_verb():
    rule = next(ln for ln in CSS.splitlines() if ln.startswith(".mc-sources .mc-note > div > .mc-link"))
    assert ".mc-page .mc-hint .mc-link" in rule and ".mc-more-list .mc-link" in rule
    assert "min-height: var(--touch-min)" in rule and "margin-block" in rule
    assert "해외 상품, 한 번에 담기" in MC                         # 고정된 제목은 그대로
    for old in ("누르면 담겨요", "제목은 담겼어요", "일부 정보만 담았어요", "내 상품에 담았어요"):
        assert old not in MC
