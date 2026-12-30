"""영어 1단계 b — 마켓 연결(/seller/markets/connect · /seller/markets/connect/<market>).

가드(`test_i18n_screen_guard.py`)는 씨앗 한 가지 상태(관리자 · 쿠팡 키 저장됨)만 잰다. 여기서는 그 밖의 상태(마켓 다섯의
단독 화면 · 아무것도 연결 안 한 가입자)와 이 화면이 새로 들인 규칙 셋을 본다 — 사람이 넣은 한국어 값은 `lang="ko"` 섬으로
남긴다 · 서버만 쓰는 낱말(칸 이름 · 도움말 · 오류 문장)은 브라우저 사전에 싣지 않는다 · JSON 호출은 부른 화면의 언어를 따른다.
그린 응답과 템플릿 · 사전 파일만 읽는다.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.seller_console import i18n, i18n_screens
from tests import _i18n_guard as G
from tests import _i18n_seeds as seeds
from tests._i18n_seeds import SENTINEL
from tests.test_i18n_screen_guard import _client, check_english_screen

SRC = Path(__file__).resolve().parents[1] / "src"
ALL, ONE = "seller_console.markets_connect", "seller_console.markets_connect_one"
MARKETS = ("coupang", "smartstore", "elevenst", "shopify", "woocommerce")


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "0")
    from src.order_webhook import app as flask_app
    flask_app.config["TESTING"] = True
    return flask_app


def test_both_screens_are_registered_english():
    assert {ALL, ONE} <= set(i18n_screens.english_screens())
    for ep in (ALL, ONE):
        entry = i18n_screens.entry(ep)
        assert ep in seeds.SEEDS and not entry["no_data"]
        assert "/seller/markets/naver-as" in entry["apis"] and "/seller/markets/connect/coupang/gogane/profile" in entry["apis"]
        for market in MARKETS:
            assert {f"/seller/markets/connect/{market}", f"/seller/markets/connect/{market}/test",
                    f"/seller/markets/connect/{market}/disconnect"} <= set(entry["apis"]), market


@pytest.mark.parametrize("market", MARKETS)
def test_each_single_market_page_is_english(app, monkeypatch, market):
    plan = seeds.SEEDS[ONE](app, monkeypatch)
    r = _client(app, "en", admin=True).get(f"/seller/markets/connect/{market}")
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    sentinels = plan["sentinels"] if market == "coupang" else []      # 사람이 넣은 주소는 쿠팡 칸에만 있다
    assert check_english_screen(html, i18n_screens.entry(ONE), sentinels) == []
    assert "<title>Connect markets | " in html and "Check connection" in html


@pytest.mark.parametrize("admin", [False, True])
def test_account_with_nothing_connected_is_english(app, admin):
    """씨앗 없이 — 키도 계정 카드도 없는 가입자가 보는 그대로."""
    for path, ep in (("/seller/markets/connect", ALL), ("/seller/markets/connect/smartstore", ONE)):
        r = _client(app, "en", admin=admin).get(path)
        assert r.status_code == 200, path
        html = r.get_data(as_text=True)
        assert check_english_screen(html, i18n_screens.entry(ep), []) == [], path
        assert "No connection details yet." in html and "Details needed" in html


def test_seeded_screen_words(app, monkeypatch):
    plan = seeds.SEEDS[ALL](app, monkeypatch)
    en = _client(app, "en", admin=True).get(plan["path"]).get_data(as_text=True)
    for text in ("<title>Connect markets | ", "Details saved", "Details needed", "Naver Smart Store", "11st", "Ship-from code", "Return center code",
                 "Purchasing-agent ship-from location (overseas)", "After-sales phone number", "Server default", "Open Coupang Wing",
                 "one address</strong> to the market allowlist", "of these addresses to the allowlist",
                 'data-label="Coupang"', f'<div class="v" lang="ko">{SENTINEL}', f'value="{SENTINEL}" lang="ko"',
                 "ktn('{n}개 칸을 채웠어요 — 확인 후 저장해 주세요.', filled)", "kt('{market} 정보를 저장했어요.'"):
        assert text in en, text
    ko = _client(app, "ko", admin=True).get(plan["path"]).get_data(as_text=True)
    # 12-30 사용성 34: 상태 낱말이 「키 저장됨/키 필요」에서 「연결 정보 저장됨/필요」로 바뀌었다.
    for text in ("연결 정보 저장됨", "연결 정보 필요", "A/S 전화번호", 'data-label="쿠팡"', f'<div class="v">{SENTINEL}', f'value="{SENTINEL}">',
                 "개 칸을 채웠어요 — 확인 후 저장해 주세요."):
        assert text in ko, text
    assert "kt(" not in ko and "ktn(" not in ko and 'lang="ko"' not in ko.split("<main", 1)[1]


def test_json_calls_follow_the_calling_screen(app, monkeypatch):
    seeds.SEEDS[ALL](app, monkeypatch)
    url, body = "/seller/markets/connect/coupang", {"values": {"NOT_A_FIELD": "1"}}
    en, ko = "Nothing to save — fields this market does not have: NOT_A_FIELD", "저장할 값이 없습니다 — 이 마켓에 없는 칸: NOT_A_FIELD"

    def ask(lang, referer):
        headers = {"Referer": referer} if referer else {}
        return _client(app, lang, admin=True).post(url, json=body, headers=headers).get_json()["error"]
    assert ask("en", "/seller/markets/connect") == en and ask("en", "http://localhost/seller/markets/connect/coupang") == en
    assert ask("en", "") == ko and ask("en", "/seller/orders") == ko and ask("en", "https://evil.example/seller/markets/connect") == ko
    assert ask("ko", "/seller/markets/connect") == ko and ask("", "/seller/markets/connect") == ko
    monkeypatch.setitem(i18n_screens.SCREENS, ALL, dict(i18n_screens.SCREENS[ALL], status="ko"))
    assert ask("en", "/seller/markets/connect") == ko


def test_after_sales_rows_keep_values_and_translate_words(app, monkeypatch):
    plan = seeds.SEEDS[ALL](app, monkeypatch)
    body = {"values": {"chezgoga": "", "default": ""}}
    ref = {"Referer": "/seller/markets/connect"}
    en = _client(app, "en", admin=True).post("/seller/markets/naver-as", json=body, headers=ref).get_json()
    ko = _client(app, "ko", admin=True).post("/seller/markets/naver-as", json=body, headers=ref).get_json()
    assert not G.hangul_in_api(en, sentinels=plan["sentinels"])
    assert [(r["account"], r["value"]) for r in en["rows"]] == [(r["account"], r["value"]) for r in ko["rows"]]
    assert [r["source"] for r in en["rows"]] == ["Set", "Default number", "None"]
    assert [r["source"] for r in ko["rows"]] == ["설정", "기본 번호", "없음"]
    # 내 스토어 칸은 번호도 기본 번호도 없는데 비운 채 눌렀다 — 저장한 게 없으니 저장했다고 하지 않는다
    assert ko["ok"] is False and ko["error"] == "번호가 비어 있어요. 번호를 넣고 저장해 주세요." and "message" not in ko
    assert en["ok"] is False and en["error"] == "The number is empty. Enter a number, then save."
    assert en["rows"][2]["label"] == "My store" and ko["rows"][2]["label"] == "내 스토어"


def test_ko_lang_marks_only_korean_values_on_english_screens(app):
    assert "ko_lang" in app.jinja_env.globals
    with app.test_request_context("/seller/markets/connect", headers={"Cookie": "kgp_lang=en"}):
        assert str(i18n.ko_lang("서울시 강남구")) == ' lang="ko"'
        assert i18n.ko_lang("123 Teheran-ro") == "" and i18n.ko_lang("") == "" and i18n.ko_lang(None) == "" and i18n.ko_lang(5000) == ""
    for cookie, path in (("ko", "/seller/markets/connect"), ("en", "/seller/guide/business")):   # 한국어 모드 · 미등록 화면 = 아무것도 안 붙인다
        with app.test_request_context(path, headers={"Cookie": f"kgp_lang={cookie}"}):
            assert i18n.ko_lang("서울시 강남구") == ""


def test_server_only_words_stay_out_of_the_browser_dictionary(app):
    """칸 이름 · 도움말 · 서버 오류 문장은 서버가 그린다 — 로그인 없이 받는 사전에는 화면 스크립트가 쓰는 말만 싣는다."""
    assert "markets_connect_server" in i18n.SERVER_ONLY_CATALOGS
    folder = SRC / "seller_console" / "locale" / "en"
    client = json.loads((folder / "markets_connect.json").read_text(encoding="utf-8"))
    server = json.loads((folder / "markets_connect_server.json").read_text(encoding="utf-8"))
    assert not set(client) & set(server)
    js = _client(app, "en").get("/seller/i18n/en.js").get_data(as_text=True)
    assert "채울 값을 찾지 못했어요." in js and "Wing 로그인 ID" not in js and "WordPress 관리자 열기" not in js
    for ep in (ALL, ONE):
        assert {"markets_connect", "markets_connect_server", "market_names"} <= set(i18n_screens.entry(ep)["catalogs"])


def test_template_keeps_data_comparisons_and_one_mechanism():
    text = (SRC / "seller_console" / "templates" / "markets_connect.html").read_text(encoding="utf-8")
    for kept in ("r.source == '설정'", "f.source == '저장값'"):       # 값으로 견주는 한국어는 그대로
        assert kept in text, kept
    assert "current_lang" not in text and "macro L(" not in text


def _post(app, lang, url, **kw):
    kw.setdefault("headers", {"Referer": "/seller/markets/connect"})
    return _client(app, lang, admin=True).post(url, **kw).get_json()


def test_coupang_refusals_read_in_english_and_korean_is_untouched(app, monkeypatch):
    """쿠팡이 불러오기를 거부하면(401·403·500) 우리가 감싼 말은 영어로 — 쿠팡 본문은 원문 그대로. 한국어 화면은 예전 문장 그대로."""
    seeds.SEEDS[ALL](app, monkeypatch)
    en = _post(app, "en", "/seller/markets/connect/coupang/lookup", json={"expected_client_id": "A00099999"})
    ret, out = en["return_centers"]["error"], en["outbound_places"]["error"]
    assert ret.startswith("Coupang authentication failed — stage=GET ") and "http_status=401" in ret
    assert '"message":"Specified signature is expired."' in ret and ret.endswith("(signed with unprefixed COUPANG_ACCESS_KEY · COUPANG_SECRET_KEY)") and len(ret) <= 300
    assert out.startswith("Coupang server error — stage=GET ") and "http_status=500" in out
    assert en["error"] == ret and not G.HANGUL.search(ret + out) and i18n.KO_MARK not in ret + out
    acct = _post(app, "en", "/seller/markets/connect/coupang/woojoo/lookup", json={})
    assert acct["outbound_places"]["error"].startswith("Coupang refused the request — ") and "http_status=403" in acct["outbound_places"]["error"]
    assert "(signed with COUPANG_WOOJOO_ACCESS_KEY …0001 (20 characters) · COUPANG_WOOJOO_SECRET_KEY 11 characters" in acct["error"]
    assert not G.HANGUL.search(acct["error"] + acct["outbound_places"]["error"])
    ko = _post(app, "ko", "/seller/markets/connect/coupang/lookup", json={"expected_client_id": "A00099999"})
    assert ko["return_centers"]["error"].startswith("쿠팡 인증 실패 — stage=GET ")
    assert ko["return_centers"]["error"].endswith("(서명 키 = 무접두 COUPANG_ACCESS_KEY · COUPANG_SECRET_KEY)")
    assert ko["outbound_places"]["error"].startswith("쿠팡 서버 오류 — ") and i18n.KO_MARK not in str(ko)


def test_storage_and_upload_failures_read_in_english(app, monkeypatch):
    seeds.SEEDS[ALL](app, monkeypatch)
    body = {"values": {"SHOPIFY_SHOP": "demo.myshopify.com"}}
    en_err, ko_err = (_post(app, lang, "/seller/markets/connect/shopify", json=body)["error"] for lang in ("en", "ko"))
    en_plain = ("We could not save your connection details. The problem is on our side. "
                "Please save again in a moment, and contact us if it keeps happening.")
    ko_plain = "연결 정보를 저장하지 못했어요 — 저희 쪽 문제예요. 잠시 후 다시 저장해 주세요. 계속되면 문의해 주세요."
    # 12-31: 판매자에겐 이 문장만. 원인 줄(오류 이름·저장소 이름)은 관리자에게만 괄호로 붙는다.
    assert en_err.startswith(en_plain) and ko_err.startswith(ko_plain)
    assert en_err in (en_plain, en_plain + " (RuntimeError: Could not connect to the database (Postgres). "
                      "Anything saved now would be lost on restart and not seen by other workers)")
    assert ko_err in (ko_plain, ko_plain + " (RuntimeError: DB(Postgres)에 연결하지 못했습니다 — 지금 저장하면 재시작 때 사라지고 다른 워커에는 보이지 않습니다)")
    for name in ("CLOUDINARY_CLOUD_NAME", "CLOUDINARY_API_KEY", "CLOUDINARY_API_SECRET", "CLOUDINARY_URL"):
        monkeypatch.delenv(name, raising=False)
    import io

    def upload(lang):
        return _post(app, lang, "/seller/markets/connect/coupang/invoice", data={"file": (io.BytesIO(b"%PDF-1.4 demo"), "a.pdf")},
                     content_type="multipart/form-data")["error"]
    en, ko = upload("en"), upload("ko")
    # 12-31 5차: 저장소가 준 사유(설정 이름)는 판매자 문장에 싣지 않는다 — 무엇을 할지만.
    assert ko == "파일을 올리지 못했어요. 잠시 후 다시 올려 주세요. 계속되면 문의해 주세요."
    assert en == "We could not upload the file. Please upload it again in a moment. If it keeps happening, contact us."


def test_untranslated_server_text_is_marked_and_counted(app, monkeypatch):
    """틀이 없는 한국어 문장은 지어내지 않는다 — 한국어 그대로, 앞에 KO 표를 붙이고, 놓친 문장으로 센다. 틀 안의 조각은 조각마다 옮긴다."""
    monkeypatch.setattr(i18n, "_message_misses", {})
    with app.test_request_context("/seller/markets/connect", headers={"Cookie": "kgp_lang=en"}):
        assert i18n.trmsg("쿠팡 거부 — stage=GET /x attempt=1 http_status=400 body={}") == (
            "Coupang refused the request — stage=GET /x attempt=1 http_status=400 body={}")
        assert i18n.trmsg("쿠팡 요청 실패(최대 3회) — 사유 미상") == "The request to Coupang failed (tried up to 3 times) — unknown reason"
        assert i18n.trmsg("저장한 값이 다시 읽히지 않습니다(2칸: A, B) — 저장소 상태 미상") == (
            "The saved values could not be read back: A, B (2) — storage status unknown")
        assert i18n.trmsg("Timeout at [주소] port [포트]") == "Timeout at [address] port [port]"
        mixed = i18n.trmsg('쿠팡 거부 — stage=GET /x body={"message":"요청하신 업체를 찾을 수 없습니다"}')
        assert mixed == 'KO · Coupang refused the request — stage=GET /x body={"message":"요청하신 업체를 찾을 수 없습니다"}'
        assert i18n.trmsg("처음 보는 문장입니다") == "KO · 처음 보는 문장입니다" and i18n.trmsg("plain") == "plain" and i18n.trmsg("") == ""
        assert i18n.message_misses() == {
            ("seller_console.markets_connect", '쿠팡 거부 — stage=GET /x body={"message":"요청하신 업체를 찾을 수 없습니다"}'): 1,
            ("seller_console.markets_connect", "처음 보는 문장입니다"): 1}
    for cookie, path in (("kgp_lang=ko", "/seller/markets/connect"), ("kgp_lang=en", "/seller/guide/business")):
        with app.test_request_context(path, headers={"Cookie": cookie}):
            assert i18n.trmsg("쿠팡 거부 — x") == "쿠팡 거부 — x" and i18n.trmsg("처음 보는 문장입니다") == "처음 보는 문장입니다"
    assert i18n.trmsg("쿠팡 거부 — x") == "쿠팡 거부 — x"                       # 요청 밖
    head = (SRC / "seller_console/templates/partials/_i18n_kt.html").read_text(encoding="utf-8")
    assert "var MARK = 'KO \\u00b7 ';" in head and i18n.KO_MARK == "KO \u00b7 " and "kgp-msg-ko" in head
    assert ".kgp-msg-ko {" in (SRC / "static/app.css").read_text(encoding="utf-8")
    cat = i18n.catalog("markets_connect_server")
    # 틀의 영어는 이 사전에 있다 — 이번 달 수집 한도 세 줄만 그 문장을 보여 주는 폰 홈의 사전에 있다(다른 곳에 흩지 않는다)
    elsewhere = [frame for frame in i18n.MESSAGE_FRAMES if frame not in cat]
    # 3단계: 로그인 화면의 틀(소셜 이름 · 저장소 사유가 낀 문장)은 로그인 사전(`auth`)에 있다.
    auth = i18n.catalog("auth")
    # 3단계: 상품 수집 화면의 틀(못 읽은 소싱처 · 링크 사유 · 빠진 칸)은 그 화면의 사전(`manual_collect`)에 있다.
    collect = i18n.catalog("manual_collect")
    # 결제 화면의 틀(결제 완료 한 줄 · 결제사가 돌려준 사유)은 그 화면의 사전(`billing`)에 있다.
    billing = i18n.catalog("billing")
    paid = [frame for frame in elsewhere if frame in billing]
    assert set(paid) == {
        "{plan} 요금제 결제가 완료되었습니다.",
        "현재 {plan} 요금제가 적용 중이에요.",
        "{message} (사유: {code})",
    }
    # 고객 문의 화면의 틀(마켓 문의 자동 수집 한 줄 · 마켓 이름이 낀 결과 넷)은 그 화면의 사전(`cs`)에 있다.
    inbox = [frame for frame in elsewhere if frame in i18n.catalog("cs")]
    assert len(inbox) == 5
    # 주문 관리 화면의 틀(상태 변경 · 동기화 · 운송장 · 여러 건 미리보기 · 마지막 동기화 한 줄)은 그 화면의 서버 사전(`orders_server`)에 있다.
    orders = [frame for frame in elsewhere if frame in i18n.catalog("orders_server")]
    assert len(orders) == 40
    quota = [frame for frame in elsewhere if frame not in auth and frame not in collect and frame not in billing and frame not in inbox and frame not in orders]
    assert len(quota) == 3 and all(frame.startswith("이번 달 ") and frame in i18n.catalog("mobile_home") for frame in quota)
    assert len([frame for frame in elsewhere if frame in auth]) == 11          # 10 + 메일 링크로 들어온 뒤의 환영 한 줄
    assert len(elsewhere) - len(quota) - len(paid) - len(inbox) - len(orders) == 11 + 43                              # 로그인 11 + 상품 수집 43(등록 전 가격 관문 · 위험 항목 줄 포함 · 빠진 칸 사유는 틀 1개 · 스마트스토어 연결 보류와 마켓 이름이 낀 틀 4개)

