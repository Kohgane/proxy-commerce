"""7차(2027-01-01) — 5·6차에 새로 쓴 판매자 문장이 영어 화면에서 영어로 나가는가.

5·6차 손질은 실패 안내를 판매자 말로 바꿨다(「… 중 문제가 생겼어요」 · 마켓별 「올리지 못했어요」 · 쇼피파이 거절 사유 ·
쿠팡 불러오기 · 스마트스토어 연결 보류). 그 문장이 **영어로 등록된 화면이 부른 주소**로 나갈 때 사전에 없으면 영어 화면에
한국어 한 줄(KO 표)이 뜬다. 여기서는

  1. 영어 화면이 부르는 주소를 아래층만 갈아 끼워 **실패시키고** JSON 문장이 영어인지 본다(바깥 호출 0).
  2. 그 문장들을 표로 적어, 보이는 화면의 문맥에서 공개 도우미(`i18n.trmsg` · `i18n.trl`)로 옮겨지는지 본다.
  3. 한국어 모드 · 한국어로 남은 화면이 부른 호출은 한 글자도 안 바뀌는지 본다.

그린 응답과 사전만 읽는다(파이썬 소스를 글자로 읽지 않는다).
"""
from __future__ import annotations

import re

import pytest

from src.seller_console import i18n, i18n_screens
from tests import _i18n_seeds as seeds
from tests.test_i18n_screen_guard import _client

HANGUL = re.compile(r"[\u3131-\u318E\uAC00-\uD7A3]")
SELLER = {"user_id": "u-r7", "user_email": "r7@example.com", "user_role": "seller"}

COLLECT, CONNECT, MARKETS, TOKENS, ME = ("/seller/collect", "/seller/markets/connect/coupang", "/seller/markets",
                                         "/seller/me/tokens", "/seller/me")


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "0")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    from src.order_webhook import app as flask_app
    flask_app.config["TESTING"] = True
    return flask_app


def _english(text) -> bool:
    return bool(text) and isinstance(text, str) and not HANGUL.search(text) and i18n.KO_MARK not in text


def _post(app, lang, path, body, referer, session=SELLER):
    r = _client(app, lang, session=session).post(path, json=body, headers={"Referer": referer})
    return r, (r.get_json(silent=True) or {})


# ── 2. 문장 표 — (부른 화면, 부른 주소, 아래층이 만든 한국어 문장) ───────────────────────
#: 상품 수집 화면의 「저장하고 등록」 — 등록 몸통 · 쇼피파이 · 스마트스토어 보류가 한국어로 만든 사유와 조치 한 줄.
UPLOAD = (
    "등록 결과를 확인하지 못했어요. 다시 등록하기 전에 마켓에서 먼저 확인해 주세요.",
    "지금은 마켓에 등록할 수 없어요. 잠시 뒤 다시 시도해 주세요.",
    "지금은 번역할 수 없어 원문 그대로 두었어요. 문의해 주세요.",
    "저장 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요.",
    "쿠팡에 올리지 못했어요. 잠시 뒤 다시 등록해 주세요.",
    "스마트스토어에 올리지 못했어요. 잠시 뒤 다시 등록해 주세요.",
    "11번가에 올리지 못했어요. 잠시 뒤 다시 등록해 주세요.",
    "WooCommerce에 올리지 못했어요. 잠시 뒤 다시 등록해 주세요.",
    "쇼피파이에 올리지 못했어요. 잠시 뒤 다시 등록해 주세요.",
    "판매가가 0원이라 올리지 않았어요.",
    "지금은 쿠팡에 올릴 수 없어요. 문의해 주세요.",
    "지금은 스마트스토어에 올릴 수 없어요. 문의해 주세요.",
    "지금은 11번가에 올릴 수 없어요. 문의해 주세요.",
    "지금은 WooCommerce에 올릴 수 없어요. 문의해 주세요.",
    "지금은 쇼피파이에 올릴 수 없어요. 문의해 주세요.",                     # 표에 없는 마켓 이름 — 틀로 푼다
    "상품명, 가격, 이미지가 모두 채워졌는지 확인하세요.",
    "스마트스토어 연결은 10분마다 다시 확인해요 — 연결되면 그때 보냅니다(그 전엔 보내지 않아요).",
    # 쇼피파이가 거절한 사유 · 연결 사유
    "쇼피파이가 상품명이 비어 있다고 알려 왔어요. 상품명을 넣은 뒤 다시 등록해 주세요.",
    "상품명이 쇼피파이가 받는 길이를 넘었어요. 상품명을 줄인 뒤 다시 등록해 주세요.",
    "쇼피파이가 판매가를 받아 주지 않았어요. 판매가가 0보다 큰 숫자인지 확인한 뒤 다시 등록해 주세요.",
    "쇼피파이가 상품 이미지를 불러오지 못했어요. 이미지 주소가 열리는지 확인하거나 다른 이미지로 바꾼 뒤 다시 등록해 주세요.",
    "옵션 수가 쇼피파이가 받는 한도를 넘었어요. 옵션을 줄인 뒤 다시 등록해 주세요.",
    "쇼피파이가 연결 정보를 받아 주지 않았어요. 마켓 연결 › 쇼피파이에서 연결 정보를 다시 넣고 ‘연결 확인’을 눌러 주세요.",
    "쇼피파이 앱에 상품을 올릴 권한이 없어요. 쇼피파이 관리자에서 앱의 상품 권한(읽기·쓰기)을 켜 주세요.",
    "쇼피파이 상점을 찾지 못했어요. 마켓 연결 › 쇼피파이에서 상점 주소를 확인해 주세요.",
    "쇼피파이가 잠시 요청을 받지 않아요. 몇 분 뒤 다시 등록해 주세요.",
    "쇼피파이 쪽에 잠시 문제가 있어요. 몇 분 뒤 다시 등록해 주세요.",
    "쇼피파이가 등록을 받아 주지 않았어요. 상품 정보를 확인한 뒤 다시 등록해 주세요.",
    "쇼피파이와 연결이 잠시 안 됐어요. 몇 분 뒤 다시 등록해 주세요.",
    "쇼피파이 연결 정보가 아직 없어요. 마켓 연결 화면에서 입력해 주세요.",
    "쇼피파이에 올리기 전에 확인이 필요해요 — 상품명은 필수입니다.",
    "쇼피파이에 올리기 전에 확인이 필요해요 — 가격은 숫자로 입력해야 합니다.",
    "쇼피파이에 올리기 전에 확인이 필요해요 — 가격은 0 이상이어야 합니다.",
    "쇼피파이에 올리기 전에 확인이 필요해요 — 재고는 0 이상이어야 합니다.",
    # 스마트스토어 연결 보류(전송 전) — 공용 스토어를 함께 쓰는 사람 · 자기 키로 파는 사람
    "스마트스토어 연결이 아직 확인되지 않았어요.",
    "전송 전에 보류했습니다 — 스마트스토어 연결이 아직 확인되지 않았어요.",
    "전송 전에 보류했습니다 — 셰고가 — 스마트스토어 연결이 아직 확인되지 않았어요.",
    "전송 전에 보류했습니다 — 고코스모스 — 스마트스토어 키 미설정 — 오너에게 요청",
    "전송 전에 보류했습니다 — 스마트스토어 키가 아직 없어요 — 마켓 연결에서 내 키를 넣어 주세요.",
    "전송 전에 보류했습니다 — 스마트스토어 연결을 지금은 확인할 수 없어요 — 잠시 뒤 다시 해 주세요.",
    "전송 전에 보류했습니다 — 네이버가 고가브릿지 주소를 아직 허용하지 않아요 — 마켓 연결 화면 위쪽의 주소를 네이버 커머스API센터의 「API 호출 IP」에 넣어 주세요.",
    "전송 전에 보류했습니다 — 스마트스토어 키가 맞지 않아요 — 마켓 연결에서 Client ID와 Client Secret을 다시 넣어 주세요.",
    "전송 전에 보류했습니다 — 네이버와 연결이 잠시 안 됐어요 — 몇 분 뒤 다시 해 주세요. 키는 그대로 두면 돼요.",
    "전송 전에 보류했습니다 — 네이버가 연결을 받아 주지 않았어요 — 마켓 연결에서 연결 정보와 허용 주소를 확인해 주세요.",
    "입력한 뒤 이 사전검증을 다시 눌러 주세요.",
    "몇 분 뒤 「다시 검증」을 눌러 주세요.",
    "고친 뒤 마켓 연결에서 「연결 확인」을 누르고 사전검증을 다시 눌러 주세요.",
    "전송 전에 보류했습니다 — 쿠팡 연결 정보가 아직 없어요. 마켓 연결 화면에서 입력해 주세요.",
    "11번가 연결 정보가 아직 없어요. 마켓 연결 화면에서 입력해 주세요.",
    # 수집한 상품에서 빠진 칸의 사유(미리보기 · 초안 상태)
    "이 페이지에서 사진 자리를 찾지 못했어요. 상품 상세 화면에서 다시 수집해 주세요.",
    "이 페이지에서 상세 사진 자리를 찾지 못했어요. 상품 상세 화면에서 다시 수집해 주세요.",
    "이 페이지에서 옵션 자리를 찾지 못했어요. 상품 상세 화면에서 다시 수집해 주세요.",
    "사진 3장이 아직 안 떠 있었어요. 화면을 끝까지 내린 뒤 다시 수집해 주세요.",
    "페이지에는 있는데 읽지 못했어요. 다시 수집해 보시고, 계속되면 직접 넣어 주세요.",
    "왜 빠졌는지 확인하지 못했어요. 다시 수집하거나 직접 넣어 주세요.",
)
#: 마켓 연결 화면 — 쿠팡 출고지 불러오기 · 인보이스 올리기 · 저장 · 연결 확인.
CONNECT_SAYS = (
    "쿠팡이 연결 정보를 받아 주지 않았어요. Access Key와 Secret Key, 업체코드를 다시 확인해 주세요.",
    "쿠팡이 요청을 받아 주지 않았어요. 연결 정보와 허용 목록의 주소를 확인해 주세요.",
    "쿠팡과 연결이 잠시 안 됐어요. 키는 그대로 두고 몇 분 뒤 다시 눌러 주세요.",
    "쿠팡 연결 정보를 읽지 못했어요. 마켓 연결 › 쿠팡에서 연결 정보를 다시 저장해 주세요.",
    "쿠팡 연결 정보가 서로 맞지 않아요. 마켓 연결 › 쿠팡에서 연결 정보를 다시 넣고 저장해 주세요.",
    "쿠팡 연결 정보를 먼저 저장해 주세요. 마켓 연결 › 쿠팡에서 넣을 수 있어요.",
    "파일을 올리지 못했어요. 잠시 후 다시 올려 주세요. 계속되면 문의해 주세요.",
    "파일은 올렸지만 저장하지 못했어요 — 저희 쪽 문제예요. 잠시 후 다시 올려 주세요. 계속되면 문의해 주세요.",
    "입력한 연결 정보를 읽지 못했어요. 화면을 새로고침한 뒤 다시 저장해 주세요.",
    "연결을 확인하지 못했어요. 잠시 뒤 다시 눌러 주세요.",
    "저장할 값이 없어요. 칸에 값을 넣은 뒤 다시 저장해 주세요.",
    "스마트스토어 키가 맞지 않아요 — 마켓 연결에서 Client ID와 Client Secret을 다시 넣어 주세요.",
    "네이버가 연결을 받아 주지 않았어요 — 마켓 연결에서 연결 정보와 허용 주소를 확인해 주세요.",
    "연결과 등록 준비 상태를 확인했어요.",
)
MARKETS_SAYS = ("마켓 연결 진단 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요.", "연결과 등록 준비 상태를 확인했어요.")
TOKENS_SAYS = (
    "연결 키 발급 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요.",
    "어느 연결 키인지 알 수 없어요. 화면을 새로고침한 뒤 다시 눌러 주세요.",
    "연결 키 회수 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요.",
    "연결 키 삭제 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요.",
)
ME_SAYS = ("계정 비활성화 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요.",)

TABLE = ([(COLLECT, "/seller/collect/upload", s) for s in UPLOAD]
         + [(CONNECT, "/seller/markets/connect/coupang/lookup", s) for s in CONNECT_SAYS]
         + [(MARKETS, "/seller/markets/integration-diagnostics", s) for s in MARKETS_SAYS]
         + [(TOKENS, "/seller/me/tokens/generate", s) for s in TOKENS_SAYS]
         + [(ME, "/seller/me/deactivate", s) for s in ME_SAYS])


@pytest.mark.parametrize("screen,api,ko", TABLE, ids=[f"{t[0].rsplit('/', 1)[-1]}-{i}" for i, t in enumerate(TABLE)])
def test_every_listed_sentence_translates_on_the_screen_that_shows_it(app, screen, api, ko):
    with app.test_request_context(api, method="POST", headers={"Cookie": "kgp_lang=en", "Referer": f"http://localhost{screen}"}):
        assert i18n.screen_is_en(), (screen, api)
        said = i18n.trmsg(ko)
        assert _english(said), said
    # 한국어 모드 · 한국어로 남은 화면(수집한 상품)이 부른 호출 · 요청 밖은 받은 글자 그대로다
    for cookie, referer in (("kgp_lang=ko", screen), ("kgp_lang=en", "/seller/collect/history")):
        with app.test_request_context(api, method="POST", headers={"Cookie": cookie, "Referer": f"http://localhost{referer}"}):
            assert i18n.trmsg(ko) == ko
    assert i18n.trmsg(ko) == ko


def test_store_name_we_do_not_know_stays_korean_and_is_marked(app):
    """틀에 끼는 스토어 이름이 사전에 없으면 지어내지 않는다 — 문장은 옮기고 KO 표를 붙인다."""
    with app.test_request_context("/seller/collect/upload", method="POST",
                                  headers={"Cookie": "kgp_lang=en", "Referer": f"http://localhost{COLLECT}"}):
        said = i18n.trmsg("전송 전에 보류했습니다 — 처음 보는 가게 — 스마트스토어 연결이 아직 확인되지 않았어요.")
    assert said == "KO · Held before sending — 처음 보는 가게 — the Naver Smart Store connection has not been confirmed yet."


def test_slot_leading_frames_do_not_swallow_the_fixed_head(app):
    """자리로 시작하는 틀(스토어 · 마켓 이름)은 앞머리가 정해진 틀 뒤에 있다 — 「전송 전에 보류했습니다」까지 이름으로 삼키지 않는다."""
    frames = list(i18n.MESSAGE_FRAMES)
    head = frames.index("전송 전에 보류했습니다 — {why}")
    mine = ("{store} — 스마트스토어 연결이 아직 확인되지 않았어요.", "{store} — 스마트스토어 키 미설정 — 오너에게 요청",
            "지금은 {label}에 올릴 수 없어요. 문의해 주세요.", "{market} 연결 정보가 아직 없어요. 마켓 연결 화면에서 입력해 주세요.")
    cat = i18n.catalog("manual_collect")
    for frame in mine:
        assert frames.index(frame) > head and frame in cat, frame
    with app.test_request_context("/seller/collect/upload", method="POST",
                                  headers={"Cookie": "kgp_lang=en", "Referer": f"http://localhost{COLLECT}"}):
        assert i18n.trmsg("전송 전에 보류했습니다 — 쿠팡 연결 정보가 아직 없어요. 마켓 연결 화면에서 입력해 주세요.") == (
            "Held before sending — No Coupang connection details yet. Enter them on the Market connection screen.")
        assert i18n.trmsg("셰고가 — 스마트스토어 연결이 아직 확인되지 않았어요.") == (
            "Chezgoga — the Naver Smart Store connection has not been confirmed yet.")
        # 통째로 적힌 문장이 틀보다 먼저다(네 마켓의 문장은 예전 그대로)
        assert i18n.trmsg("지금은 쿠팡에 올릴 수 없어요. 문의해 주세요.") == cat["지금은 쿠팡에 올릴 수 없어요. 문의해 주세요."]


def test_same_sentence_reads_the_same_on_both_screens():
    """스마트스토어 연결 사유는 마켓 연결 화면과 상품 수집 화면에 같이 나온다 — 두 사전의 영어가 같다."""
    collect = i18n.catalog("manual_collect")
    connect = dict(i18n.catalog("markets_connect"), **i18n.catalog("markets_connect_server"))
    shared = [ko for ko in collect if ko in connect and ("스마트스토어" in ko or ko.startswith("네이버"))]
    assert len(shared) >= 6
    for ko in shared:
        assert collect[ko] == connect[ko], ko


def test_market_settings_badge_word_has_english(app):
    """기본 등록 마켓 화면의 스마트스토어 줄 배지 낱말(「연결 확인 안 됨」) — 정해진 낱말이라 `trl`이 옮긴다."""
    assert i18n_screens.status("seller_console.settings_markets") == "en"
    with app.test_request_context("/seller/settings", headers={"Cookie": "kgp_lang=en"}):
        assert i18n.trl("연결 확인 안 됨") == "connection not confirmed"
    with app.test_request_context("/seller/settings", headers={"Cookie": "kgp_lang=ko"}):
        assert i18n.trl("연결 확인 안 됨") == "연결 확인 안 됨"


def test_market_settings_pending_badge_is_english_on_the_english_screen(app, monkeypatch):
    """배지 낱말은 화면이 `trl`로 옮긴다 — 옮긴 낱말에는 `lang="ko"`가 안 붙고, 사전에 없는 사유(원문)만 한국어 표시가 남는다."""
    from src.seller_console import views
    rows = [{"code": "smartstore:a", "label": "스마트스토어", "connected": True, "pending": True, "pending_head": "연결 확인 안 됨"},
            {"code": "smartstore:b", "label": "스마트스토어", "connected": True, "pending": True, "pending_head": "가나다라 원문"},
            {"code": "coupang", "label": "쿠팡", "connected": True, "pending": True, "pending_head": ""}]
    monkeypatch.setattr(views, "_market_rows", lambda base, product=None: (rows, {"codes": [], "label": ""}))
    en = _client(app, "en", session=SELLER).get("/seller/settings").get_data(as_text=True)
    assert '<span class="small text-muted">— connection not confirmed</span>' in en
    assert '<span class="small text-muted" lang="ko">— 가나다라 원문</span>' in en
    assert '<span class="small text-muted">— pending approval</span>' in en
    ko = _client(app, "ko", session=SELLER).get("/seller/settings").get_data(as_text=True)
    for word in ("연결 확인 안 됨", "가나다라 원문", "승인 대기"):
        assert f'<span class="small text-muted">— {word}</span>' in ko, word


# ── 1. 주소를 실패시켜 본다 ───────────────────────────────────────────────────
PRODUCT = {"title": "Canvas bag", "price": "12.5", "currency": "USD", "images": ["https://img.example/a.jpg"]}


def _hold_smartstore(monkeypatch, *, own_key: bool, raw: str):
    """스마트스토어 토큰 실측을 실패로 — 네이버를 부르지 않는다(실측 함수만 갈아 끼운다)."""
    from src.seller_console import market_cred_view, market_credentials, smartstore_routing, upload_dispatcher
    monkeypatch.setattr(upload_dispatcher, "smartstore_approved", lambda *a, **k: False)
    monkeypatch.setattr(smartstore_routing, "probe", lambda *a, **k: {"ok": False, "state": "fail", "raw": raw, "at": ""})
    monkeypatch.setattr(market_cred_view, "current_naver_account", lambda *a, **k: "" if own_key else "chezgoga")
    monkeypatch.setattr(market_credentials, "isolation_active", lambda *a, **k: own_key)
    monkeypatch.setattr(smartstore_routing, "store_label", lambda store: "셰고가" if store == "chezgoga" else str(store))


@pytest.mark.parametrize("own_key,raw,ko_part,en_part", [
    (False, "HTTP 403 GW.IP_NOT_ALLOWED", "셰고가 — 스마트스토어 연결이 아직 확인되지 않았어요.",
     "Chezgoga — the Naver Smart Store connection has not been confirmed yet."),
    (True, "HTTP 401 invalid_client", "스마트스토어 키가 맞지 않아요", "The Smart Store key is not right."),
    (True, "HTTP 400 처음 보는 응답", "네이버가 연결을 받아 주지 않았어요", "Naver refused the connection."),
], ids=["shared-store", "own-key-wrong", "own-key-refused"])
def test_upload_held_for_smartstore_connection_reads_in_english(app, monkeypatch, own_key, raw, ko_part, en_part):
    plan = seeds.SEEDS["seller_console.collect"](app, monkeypatch)
    _hold_smartstore(monkeypatch, own_key=own_key, raw=raw)
    session = dict(plan["session"], user_role="seller")
    body = {"product": PRODUCT, "markets": ["smartstore"], "item_id": "c-1"}
    r, en = _post(app, "en", "/seller/collect/upload", body, COLLECT, session)
    _r, ko = _post(app, "ko", "/seller/collect/upload", body, COLLECT, session)
    row, ko_row = en["result"]["results"][0], ko["result"]["results"][0]
    assert r.status_code == 200 and row["error_code"] == ko_row["error_code"] == "smartstore_token_failed"
    assert ko_part in ko_row["message"] and ko_row["message"].startswith("전송 전에 보류했습니다 — ")
    assert en_part in row["message"] and _english(row["message"]) and _english(row["hint"]), row
    assert raw not in row["message"] and raw not in ko_row["message"]          # 응답 원문은 판매자 문장에 없다
    # 같은 호출을 한국어로 남은 화면이 부르면 한국어 그대로다
    _r, kept = _post(app, "en", "/seller/collect/upload", body, "/seller/collect/history", session)
    assert kept["result"]["results"][0]["message"] == ko_row["message"]


def test_upload_that_blows_up_reads_in_english(app, monkeypatch):
    plan = seeds.SEEDS["seller_console.collect"](app, monkeypatch)
    from src.seller_console import views

    class Broken:
        def dispatch(self, *a, **k):
            raise RuntimeError("connection reset by peer")

    monkeypatch.setattr(views, "_get_upload_dispatcher", lambda: Broken())
    session = dict(plan["session"], user_role="seller")
    body = {"product": PRODUCT, "markets": ["coupang"]}
    r, en = _post(app, "en", "/seller/collect/upload", body, COLLECT, session)
    assert r.status_code == 500 and _english(en["error"]) and "RuntimeError" not in en["error"] and "reset" not in en["error"]
    r, ko = _post(app, "ko", "/seller/collect/upload", body, COLLECT, session)
    assert r.status_code == 500 and ko["error"] == "등록 결과를 확인하지 못했어요. 다시 등록하기 전에 마켓에서 먼저 확인해 주세요."
    monkeypatch.setattr(views, "_get_upload_dispatcher", lambda: None)
    r, en = _post(app, "en", "/seller/collect/upload", body, COLLECT, session)
    assert r.status_code == 503 and _english(en["error"])


def test_save_that_blows_up_reads_in_english(app, monkeypatch):
    plan = seeds.SEEDS["seller_console.collect"](app, monkeypatch)
    from src.seller_console import market_status_sheets

    class Broken:
        def __init__(self, *a, **k):
            raise RuntimeError("sheet backend down")

    monkeypatch.setattr(market_status_sheets, "MarketStatusSheetsAdapter", Broken)
    body = {"title": "Canvas bag", "price": "12", "currency": "USD"}
    r, en = _post(app, "en", "/seller/collect/save", body, COLLECT, plan["session"])
    assert r.status_code == 500 and _english(en["error"]) and "sheet backend" not in en["error"]
    r, ko = _post(app, "ko", "/seller/collect/save", body, COLLECT, plan["session"])
    assert r.status_code == 500 and ko["error"] == "저장 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."


def test_connection_check_that_blows_up_reads_in_english(app, monkeypatch):
    from src.seller_console import market_integration_diagnostics as diag

    def boom(*a, **k):
        raise RuntimeError("socket closed")

    monkeypatch.setattr(diag, "run_market_diagnostic", boom)
    monkeypatch.setattr(diag, "run_all_market_diagnostics", boom)
    r, en = _post(app, "en", "/seller/markets/connect/shopify/test", {"values": {}}, "/seller/markets/connect/shopify")
    assert r.status_code == 500 and _english(en["error"]) and "socket" not in en["error"]
    r, ko = _post(app, "ko", "/seller/markets/connect/shopify/test", {"values": {}}, "/seller/markets/connect/shopify")
    assert r.status_code == 500 and ko["error"] == "연결을 확인하지 못했어요. 잠시 뒤 다시 눌러 주세요."
    # 마켓 현황의 연결 점검(읽기 · 다시 점검)
    c = _client(app, "en", session=SELLER)
    r = c.get("/seller/markets/integration-diagnostics", headers={"Referer": MARKETS})
    assert r.status_code == 500 and _english(r.get_json()["error"])
    r, en = _post(app, "en", "/seller/markets/integration-diagnostics", {"market": "shopify"}, MARKETS)
    assert r.status_code == 500 and _english(en["error"])
    r, ko = _post(app, "ko", "/seller/markets/integration-diagnostics", {"market": "shopify"}, MARKETS)
    assert ko["error"] == "마켓 연결 진단 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."


def test_bad_connection_form_reads_in_english(app):
    r, en = _post(app, "en", "/seller/markets/connect/shopify", {"values": "not-a-form"}, "/seller/markets/connect/shopify")
    assert r.status_code == 400 and _english(en["error"])
    r, ko = _post(app, "ko", "/seller/markets/connect/shopify", {"values": "not-a-form"}, "/seller/markets/connect/shopify")
    assert ko["error"] == "입력한 연결 정보를 읽지 못했어요. 화면을 새로고침한 뒤 다시 저장해 주세요."


@pytest.mark.parametrize("raw", ["쿠팡 거부 — stage=GET /x body=forbidden", "쿠팡 인증 실패 — signature", "쿠팡 서버 오류 — 502"],
                         ids=["refused", "keys", "later"])
def test_coupang_lookup_failure_reads_in_english(app, monkeypatch, raw):
    from src.seller_console import coupang_shipping_lookup as lookup

    class Uploader:
        access_key, secret_key, vendor_id = "ak", "sk", "A00000001"

        def _api_request(self, *a, **k):
            return {"error": raw}

    monkeypatch.setattr(lookup, "_uploader", lambda *a, **k: Uploader())
    r, en = _post(app, "en", "/seller/markets/connect/coupang/lookup", {}, CONNECT)
    assert r.status_code == 409 and _english(en["error"]) and raw not in en["error"], en
    r, ko = _post(app, "ko", "/seller/markets/connect/coupang/lookup", {}, CONNECT)
    assert r.status_code == 409 and HANGUL.search(ko["error"]) and raw not in ko["error"]


def test_connection_key_routes_that_blow_up_read_in_english(app, monkeypatch):
    from src.auth import personal_tokens

    def boom(*a, **k):
        raise RuntimeError("token store down")

    monkeypatch.setattr(personal_tokens, "generate_token", boom)
    monkeypatch.setattr(personal_tokens, "revoke_token", boom, raising=False)
    r, en = _post(app, "en", "/seller/me/tokens/generate", {}, TOKENS)
    assert r.status_code == 500 and _english(en["error"]) and "token store" not in en["error"]
    r, ko = _post(app, "ko", "/seller/me/tokens/generate", {}, TOKENS)
    assert ko["error"] == "연결 키 발급 중 문제가 생겼어요. 잠시 뒤 다시 시도해 주세요."
    r, en = _post(app, "en", "/seller/me/tokens/revoke", {}, TOKENS)
    assert r.status_code == 400 and _english(en["error"])
