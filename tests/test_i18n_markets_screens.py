"""영어 1단계 b — 마켓 현황(/seller/markets)과 기본 등록 마켓(/seller/settings).

가드(`test_i18n_screen_guard.py`)는 씨앗 한 가지 상태만 잰다. 여기서는 그 밖의 상태(빈 계정·읽기 실패·공개 가입자·저장 뒤)와
이 화면들이 새로 들인 규칙 둘을 본다 — JSON 호출은 **부른 화면**의 언어를 따른다 · 데이터에서 온 이름은 `trl`로 옮긴다.
그린 응답과 템플릿·사전·CSS 파일만 읽는다.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from src.seller_console import i18n, i18n_screens
from tests import _i18n_guard as G
from tests import _i18n_seeds as seeds
from tests._i18n_seeds import SENTINEL
from tests.test_i18n_screen_guard import _client, check_english_screen

SRC = Path(__file__).resolve().parents[1] / "src"
MARKETS, SETTINGS = "seller_console.markets_overview", "seller_console.settings_markets"


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "0")
    from src.order_webhook import app as flask_app
    flask_app.config["TESTING"] = True
    return flask_app


def _problems(app, path, endpoint, admin=False, sentinels=()):
    r = _client(app, "en", admin=admin).get(path)
    assert r.status_code == 200, path
    return check_english_screen(r.get_data(as_text=True), i18n_screens.entry(endpoint), list(sentinels))


def test_both_screens_are_registered_english():
    assert {MARKETS, SETTINGS} <= set(i18n_screens.english_screens())
    for ep in (MARKETS, SETTINGS):
        assert ep in seeds.SEEDS and not i18n_screens.entry(ep)["no_data"]


@pytest.mark.parametrize("admin", [False, True])
def test_empty_account_is_english(app, monkeypatch, admin):
    """등록이 하나도 없는 계정 — 빈 안내 문장과 접힌 연결 점검까지 영어."""
    from src.seller_console import views
    monkeypatch.setattr(views, "_my_listings", lambda **_kw: [])
    assert _problems(app, "/seller/markets", MARKETS, admin) == []
    html = _client(app, "en", admin=admin).get("/seller/markets").get_data(as_text=True)
    assert "No listings yet.<br>Once you upload products to a market" in html or "Listings by store" in html
    assert "No listings match these filters." in html and ">0 listings<" in html
    assert _problems(app, "/seller/settings", SETTINGS, admin, [w for w in _allow_names()]) == []


def _allow_names():
    from src.services import risk_gate
    return sorted(risk_gate.allowlist()) + [c["label"] for c in risk_gate.allow_candidates()]


def test_read_failure_notice_is_english(app, monkeypatch):
    from src.seller_console import views

    def boom(**_kw):
        raise RuntimeError("db down")
    monkeypatch.setattr(views, "_my_listings", boom)
    html = _client(app, "en").get("/seller/markets").get_data(as_text=True)
    assert html.count("Could not read your listings. Refresh in a moment.") == 2 and "Counts not checked yet" in html
    assert _problems(app, "/seller/markets", MARKETS) == []
    ko = _client(app, "ko").get("/seller/markets").get_data(as_text=True)
    assert ko.count("등록 기록을 읽지 못했어요. 잠시 뒤 새로고침해 주세요.") == 2 and "등록 건수 확인 전" in ko


def test_public_seller_sees_plain_market_names(app, monkeypatch):
    """공개 가입자(계정 이름 없이 마켓 이름만) — 「쿠팡」「스마트스토어」「11번가」가 정한 영어 이름으로 나온다."""
    plan = seeds.SEEDS[MARKETS](app, monkeypatch)
    from src.seller_console import market_pick
    monkeypatch.setattr(market_pick, "session_is_shared", lambda *a, **k: False)
    html = _client(app, "en").get("/seller/markets").get_data(as_text=True)
    assert check_english_screen(html, i18n_screens.entry(MARKETS), plan["sentinels"]) == []
    for name in ('<span class="mk-store-nm">Coupang</span>', '<span class="mk-store-nm">Naver Smart Store</span>',
                 '<span class="mk-store-nm">11st</span>'):
        assert name in html, name
    assert "Gogane" not in html and "Woojoo" not in html


def test_seeded_screen_words(app, monkeypatch):
    plan = seeds.SEEDS[MARKETS](app, monkeypatch)
    en = _client(app, "en", admin=True).get(plan["path"]).get_data(as_text=True)
    for text in ("<title>Market status | ", "Coupang Gogane", "Naver Smart Store Chezgoga", "₩32,000", "Old record · price anomaly",
                 "Rejected for the product name.", "33 listings · old records not counted", "Not on sale yet",
                 "ktn('{n}건 확인 중…', checked)", "toLocaleString('sv-SE'", 'data-market-steps="coupang" lang="ko"'):
        assert text in en, text
    ko = _client(app, "ko", admin=True).get(plan["path"]).get_data(as_text=True)
    for text in ("쿠팡 고가네", "32,000원", "옛 기록 · 가격 이상", "33건 · 옛 기록은 집계 제외", "btn.textContent = checked + '건 확인 중…';",
                 "toLocaleString('ko-KR'", 'data-market-steps="coupang"></ul>'):
        assert text in ko, text
    assert "ktn(" not in ko and 'lang="ko"' not in ko.split("<main", 1)[1]


def test_settings_save_messages(app, monkeypatch):
    from src.seller_console import market_pick
    saved = {}
    monkeypatch.setattr(market_pick, "save_default", lambda sc, codes, by="": saved.update(codes=list(codes)))
    monkeypatch.setattr(market_pick, "get_default", lambda sc: saved.get("codes") or [])
    for lang, done, cleared in (("en", "Saved. These markets start checked from the next card.", "Setting cleared."),
                                ("ko", "저장했어요 — 다음 카드부터 이 마켓이 처음 체크돼요.", "설정을 비웠어요.")):
        c = _client(app, lang)
        assert done in c.post("/seller/settings", data={"codes": ["coupang"]}).get_data(as_text=True)
        assert cleared in c.post("/seller/settings", data={}).get_data(as_text=True)


def test_json_calls_follow_the_calling_screen(app, monkeypatch):
    """★ JSON 주소는 부른 화면(Referer)의 언어를 따른다 — 영어 화면이 부르면 영어, 한국어 화면·출처 없음·다른 사이트면 한국어."""
    en, ko = "A market value is required.", "market 값이 필요합니다."
    url = "/seller/markets/integration-diagnostics"

    def ask(lang, referer):
        headers = {"Referer": referer} if referer else {}
        return _client(app, lang).post(url, json={}, headers=headers).get_json()["error"]
    assert ask("en", "/seller/markets") == en and ask("en", "http://localhost/seller/markets?state=sale") == en
    assert ask("en", "") == ko and ask("en", "/seller/orders") == ko          # 한국어 화면이 부른 호출
    assert ask("en", "/seller/settings") == ko                                   # 영어 화면이어도 제 apis에 없는 주소
    assert ask("en", "https://evil.example/seller/markets") == ko and ask("en", "/no/such/page") == ko
    assert ask("ko", "/seller/markets") == ko and ask("", "/seller/markets") == ko
    risk = _client(app, "en").post("/seller/settings/risk-allow", json={"label": ""}, headers={"Referer": "/seller/settings"})
    assert risk.status_code == 400 and risk.get_json()["error"] == "No name to allow."
    # 화면 등록이 한국어로 돌아가면 그 화면이 부른 호출도 한국어
    monkeypatch.setitem(i18n_screens.SCREENS, MARKETS, dict(i18n_screens.SCREENS[MARKETS], status="ko"))
    assert ask("en", "/seller/markets") == ko


def test_sync_rows_keep_values_and_translate_words(app, monkeypatch):
    plan = seeds.SEEDS[MARKETS](app, monkeypatch)
    body = {"marketplace": "all", "since": "2026-12-23T00:00:00+00:00"}
    en = _client(app, "en", admin=True).post("/seller/markets/sync", json=body, headers={"Referer": "/seller/markets"}).get_json()
    ko = _client(app, "ko", admin=True).post("/seller/markets/sync", json=body, headers={"Referer": "/seller/markets"}).get_json()
    assert not G.hangul_in_api(en, sentinels=plan["sentinels"]) and len(en["failed"]) == 7 == len(ko["failed"])
    for a, b in zip(en["rows"], ko["rows"]):                      # 값(키·성공 여부·가격·갈래)은 같고 사람용 글자만 다르다
        assert {k: a.get(k) for k in ("key", "ok", "price", "bucket", "tone", "changed", "title")} == \
               {k: b.get(k) for k in ("key", "ok", "price", "bucket", "tone", "changed", "title")}
    assert ko["rows"][0]["reason"].startswith("이 서버 주소가 마켓에") and en["rows"][0]["reason"].startswith("This server address")
    assert ko["rows"][-1]["message"].endswith("32,000원으로 확인했어요") and en["rows"][-1]["message"].endswith("· ₩32,000 confirmed")


def test_trl_rules(app, monkeypatch):
    with app.test_request_context("/seller/markets", headers={"Cookie": "kgp_lang=en"}):
        assert i18n.trl("쿠팡 고가네") == "Coupang Gogane" and i18n.trl("스마트스토어 — 셰고가") == "Naver Smart Store — Chezgoga"
        assert i18n.trl("12,000원") == "₩12,000" and i18n.trl("옛 기록 · 품절") == "Old record · sold out"
        assert i18n.trl("모르는 낱말 쿠팡") == "모르는 낱말 Coupang" and i18n.trl("") == "" and i18n.trl(None) is None
    for cookie, path in (("ko", "/seller/markets"), ("en", "/seller/guide/business")):   # 한국어 모드·미등록 화면 = 받은 값 그대로
        with app.test_request_context(path, headers={"Cookie": f"kgp_lang={cookie}"}):
            name = "쿠팡 고가네"
            assert i18n.trl(name) is name and i18n.trl("12,000원") == "12,000원"
    assert "trl" in app.jinja_env.globals


def test_templates_use_one_mechanism():
    """마켓 현황의 옛 `L(ko, en)` 매크로와 손으로 가른 언어 갈래가 사전으로 옮겨 갔다."""
    for name in ("markets.html", "market_settings.html"):
        text = (SRC / "seller_console" / "templates" / name).read_text(encoding="utf-8")
        assert "macro L(" not in text and not re.search(r"\bL\(", text) and "current_lang" not in text, name
    css = (SRC / "static" / "app.css").read_text(encoding="utf-8")
    assert ".mk-diag > summary { flex-wrap: wrap; }" in css      # 긴 영어 요약 뱃지는 다음 줄로(제목이 글자 단위로 꺾이지 않게)
