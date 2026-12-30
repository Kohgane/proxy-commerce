"""tests/test_apple_ux_polish_1229.py — 사용자 친화 UI·UX 개선 및 개발자 용어 비노출 회귀 테스트."""
from __future__ import annotations

import json
import re
from urllib.parse import urlsplit

import pytest

from tests import _pw


_BANNED_JARGON = (
    "트리거",
    "JSON",
    "특정 SKU",
    "평가 SKU",
    "새 가격 정책 룰",
    "룰 이름",
    "룰 수정",
    "룰 삭제",
    "적용 룰",
    "액션 종류",
    "액션 값",
    "액션값",
    "임계값",
    "임계치",
    "시뮬레이션만",
    "시뮬레이션 결과",
    "SKU 필터",
)


def _visible_text(html: str) -> str:
    clean = re.sub(r"<script.*?</script>|<style.*?</style>|<!--.*?-->", " ", html, flags=re.S)
    clean = re.sub(r"<[^>]+>", " ", clean)
    return re.sub(r"\s+", " ", clean)


@pytest.fixture
def app_client(monkeypatch):
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "0")
    monkeypatch.setenv("APP_ENV", "test")
    from src.order_webhook import app

    app.config["TESTING"] = True
    with app.test_client() as client:
        yield app, client


def _route_handler(app, lang: str = "ko", store_api: dict | None = None):
    def handle(route):
        url = urlsplit(route.request.url)
        if url.netloc != "kgp.test":
            return route.abort()
        path = url.path
        if store_api is not None and route.request.method == "POST":
            if path == "/seller/pricing/rules":
                body = json.loads(route.request.post_data or "{}")
                store_api["created"] = body
                return route.fulfill(
                    status=201,
                    headers={"Content-Type": "application/json"},
                    body=json.dumps({"ok": True, "rule": {"rule_id": "r-test-1", **body}}),
                )
            if path.endswith("/edit") and path.startswith("/seller/pricing/rules/"):
                body = json.loads(route.request.post_data or "{}")
                store_api["edited"] = body
                return route.fulfill(
                    status=200,
                    headers={"Content-Type": "application/json"},
                    body=json.dumps({"ok": True}),
                )
        with app.test_client() as c:
            c.set_cookie("kgp_lang", lang, domain="kgp.test")
            r = c.open(
                path + ("?" + url.query if url.query else ""),
                method=route.request.method,
                data=route.request.post_data,
                headers={"Content-Type": route.request.headers.get("content-type", "")},
            )
            route.fulfill(
                status=r.status_code,
                headers={"Content-Type": r.headers.get("Content-Type", "text/html")},
                body=r.get_data(),
            )

    return handle


@pytest.mark.parametrize(
    "path",
    [
        "/seller/pricing/rules",
        "/seller/pricing/competitors",
        "/seller/pricing/fx-impact",
        "/seller/pricing/history",
        "/seller/marketing/campaigns",
    ],
)
def test_pricing_screens_hide_developer_jargon(app_client, path):
    _app, client = app_client
    resp = client.get(path)
    assert resp.status_code == 200
    text = _visible_text(resp.get_data(as_text=True))
    found = [term for term in _BANNED_JARGON if term in text]
    assert not found, f"{path} 화면에 개발자 용어가 남아 있음: {found}"


def test_pricing_rules_has_no_raw_json_textarea(app_client):
    _app, client = app_client
    html = client.get("/seller/pricing/rules").get_data(as_text=True)
    assert "<textarea" not in html
    assert 'type="hidden" name="triggers"' in html
    assert "언제 적용할까요?" in html
    assert "항상 적용" in html
    assert "조건이 맞을 때만 적용" in html


@pytest.mark.skipif(not _pw.chromium_hits(), reason="크로미움 없음 — 정직하게 skip")
def test_pricing_rules_visual_condition_builder_e2e(app_client, monkeypatch):
    from playwright.sync_api import sync_playwright
    from src.pricing.rule import PricingRule
    from src.seller_console import views as V

    app, _client = app_client
    sample = PricingRule(
        rule_id="rule-edit-1",
        name="주말 마진 지키기",
        enabled=True,
        priority=10,
        scope_type="domain",
        scope_value="amazon.com",
        triggers=[
            {"kind": "min_margin_pct", "op": "<", "value": 18},
            {"kind": "weekday", "in": ["sat", "sun"]},
        ],
        action_kind="set_margin",
        action_value=20,
        action_floor_krw=15000,
    )

    class _FakeStore:
        def list_all(self):
            return [sample]

        def broken(self):
            return []

    monkeypatch.setattr(V, "_get_pricing_rule_store", lambda: _FakeStore())
    captured: dict = {}

    with sync_playwright() as pw:
        browser = pw.chromium.launch(**_pw.launch_opts())
        try:
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            page.route("**/*", _route_handler(app, store_api=captured))
            page.goto("http://kgp.test/seller/pricing/rules", wait_until="domcontentloaded")

            card_text = page.inner_text(".rule-card")
            assert "예상 마진율 18% 미만" in card_text
            assert "요일 토·일" in card_text
            assert "기준값 20%" in card_text
            assert "트리거" not in card_text

            # 1) 새 규칙 생성: 전체 상품 -> 범위 입력칸 숨김 -> 쇼핑몰 사이트 -> 노출
            page.click("[data-bs-target='#modalCreate']")
            page.wait_for_selector("#modalCreate.show")
            assert page.locator("#scopeValueRow").is_hidden()
            page.select_option("#scopeType", "domain")
            assert page.locator("#scopeValueRow").is_visible()
            page.fill("#createScopeValue", "taobao.com")
            page.fill("#createName", "타오바오 마진 가드")

            # 시각 조건 빌더로 마진 < 18 + 주말(토·일) 조합
            page.click("label:has(input[name='createCondMode'][value='custom'])")
            page.wait_for_selector("#createCondList .pc-cond-row")
            page.fill("#createCondList .pc-cond-row [data-role='cond-value']", "18")
            page.click("#createCondAddBtn")
            second_row = page.locator("#createCondList .pc-cond-row").nth(1)
            second_row.locator("[data-role='cond-kind']").select_option("weekday")
            second_row.locator(".pc-cond-day[data-day='sat']").wait_for()
            # 기본값 토·일 선택 상태 확인
            assert second_row.locator(".pc-cond-day[data-day='sat']").get_attribute("aria-pressed") == "true"
            assert second_row.locator(".pc-cond-day[data-day='sun']").get_attribute("aria-pressed") == "true"

            # reload를 막아 응답 payload만 검사
            page.evaluate("window.location.reload = () => {}")
            page.click("#modalCreate button:has-text('규칙 만들기')")
            page.wait_for_timeout(300)
            assert captured["created"]["scope_type"] == "domain"
            assert captured["created"]["scope_value"] == "taobao.com"
            assert captured["created"]["triggers"] == [
                {"kind": "min_margin_pct", "op": "<", "value": 18},
                {"kind": "weekday", "in": ["sat", "sun"]},
            ]

            # 2) 기존 규칙 수정 모달 복원 검증
            page.goto("http://kgp.test/seller/pricing/rules", wait_until="domcontentloaded")
            page.click(".rule-card button:has-text('수정')")
            page.wait_for_selector("#modalEdit.show")
            assert page.locator("#editScopeValueRow").is_visible()
            assert page.input_value("#editScopeValue") == "amazon.com"
            rows = page.locator("#editCondList .pc-cond-row")
            assert rows.count() == 2
            assert rows.nth(0).locator("[data-role='cond-value']").input_value() == "18"
            assert rows.nth(1).locator(".pc-cond-day[data-day='sat']").get_attribute("aria-pressed") == "true"
            assert rows.nth(1).locator(".pc-cond-day[data-day='sun']").get_attribute("aria-pressed") == "true"
            # 비교·기준을 적지 않은 예전 조건은 서버가 계산하던 뜻 그대로 다시 저장된다.
            back = page.evaluate("raw => { loadConditions('edit', raw); return collectConditions('edit'); }", [
                {"kind": "days_since_listing", "value": 30}, {"kind": "stock_qty", "value": 3},
                {"kind": "competitor_min_lt_self"}, {"kind": "season", "value": "WINTER"},
                {"kind": "date_range", "start": "2026-01-01"}])
            assert back == [
                {"kind": "days_since_listing", "op": "<", "value": 30}, {"kind": "stock_qty", "op": "<", "value": 3},
                {"kind": "competitor_min_lt_self", "margin_pct": 0}, {"kind": "season", "value": "winter"},
                {"kind": "date_range", "start": "2026-01-01"}]

        finally:
            browser.close()


@pytest.mark.skipif(not _pw.chromium_hits(), reason="크로미움 없음 — 정직하게 skip")
@pytest.mark.parametrize("lang", ["ko", "en"])
def test_manual_collect_locale_chips_sync_select(app_client, lang):
    from playwright.sync_api import sync_playwright

    app, _client = app_client
    with sync_playwright() as pw:
        browser = pw.chromium.launch(**_pw.launch_opts())
        try:
            page = browser.new_page(viewport={"width": 390, "height": 844})
            page.route("**/*", _route_handler(app, lang=lang))
            page.goto("http://kgp.test/seller/collect", wait_until="domcontentloaded")
            page.evaluate("document.getElementById('previewCard').classList.remove('d-none')")
            chips = page.locator(".mc-locale-chip")
            assert chips.count() >= 1
            first = chips.first
            code = first.get_attribute("data-locale")
            first.click()
            assert first.get_attribute("aria-pressed") == "true"
            selected = page.evaluate(
                "Array.from(document.getElementById('targetLocales').selectedOptions).map(o => o.value)"
            )
            assert code in selected
            # 힌트 문장은 시각적으로 숨겨짐
            assert "visually-hidden" in (page.locator("[data-role='multi-hint']").get_attribute("class") or "")
            assert page.evaluate("document.documentElement.scrollWidth - window.innerWidth") <= 0
        finally:
            browser.close()


@pytest.mark.skipif(not _pw.chromium_hits(), reason="크로미움 없음 — 정직하게 skip")
@pytest.mark.parametrize("width", [320, 390])
def test_start_wizard_mobile_header_and_stepper_visible(app_client, width):
    from playwright.sync_api import sync_playwright

    app, _client = app_client
    with sync_playwright() as pw:
        browser = pw.chromium.launch(**_pw.launch_opts())
        try:
            page = browser.new_page(viewport={"width": width, "height": 800})
            page.route("**/*", _route_handler(app, lang="ko"))
            page.goto("http://kgp.test/seller/start", wait_until="domcontentloaded")
            assert page.locator(".ob-skip").is_visible()
            assert page.locator("#stepper .ob-step").count() == 7     # 로그인 전 — 로그인 단계가 있다(로그인한 판매자는 6: test_round2_first_run_1230)
            assert page.locator("#stepper .ob-step").first.is_visible()
            page.locator("#stepper .ob-step").nth(1).click()          # 12-30 사용성 2차 10: 로그인 단계는 소개 바로 다음
            assert "소셜 계정으로 시작" in page.inner_text("#panel h1")
            assert page.evaluate("document.documentElement.scrollWidth - window.innerWidth") <= 0
        finally:
            browser.close()


def test_seller_templates_never_show_developer_words():
    """셀러가 보는 모든 화면 — 태그 사이 글자에 개발 용어가 없다(관리자 전용 화면은 제외)."""
    from pathlib import Path

    admin_only = re.compile(r"^(admin_|_run_age|identity_audit|translate_audit|image_translate_bench)")
    word = re.compile(r"SKU|GTIN|JSON|트리거|액션|웹훅|페이로드|스키마|KRW\)")
    hits = []
    for path in sorted(Path("src/seller_console/templates").glob("*.html")):
        if admin_only.match(path.name):
            continue
        s = path.read_text(encoding="utf8")
        s = re.sub(r"\{#.*?#\}|<!--.*?-->|/\*.*?\*/|<style.*?</style>", " ", s, flags=re.S)
        s = re.sub(r"(?m)(^|\s)//.*$", " ", s)
        s = re.sub(r"\{%.*?%\}|\{\{.*?\}\}", " ", s, flags=re.S)
        for text in re.findall(r">([^<>{}]*)<|placeholder=\"([^\"]*)\"|title=\"([^\"]*)\"|aria-label=\"([^\"]*)\"", s):
            text = " ".join(text).strip()
            if word.search(text) and (re.search("[가-힣]", text) or len(text) < 12):
                hits.append(f"{path.name}: {text[:60]}")
    assert not hits, hits


def test_not_equal_condition_survives_opening_the_editor(app_client):
    """「같지 않을 때」 조건을 열었다 저장해도 다른 비교로 바뀌지 않는다."""
    html = app_client[1].get("/seller/pricing/rules").get_data(as_text=True)
    from src.pricing import rule as pricing_rule

    ops = re.search(r"const COND_OPS = \[(.*?)\];", html, re.S).group(1)
    assert set(re.findall(r"\['([<>=!]+)'", ops)) == set(pricing_rule._OPS)
