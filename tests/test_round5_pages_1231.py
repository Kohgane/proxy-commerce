"""tests/test_round5_pages_1231.py — 판매자 화면(수집·북마클릿·요금제)에 남아 있던 개발자 말을 걷어낸 것이 다시 돌아오지 않게.

화면은 실제로 그려서(Flask 테스트 클라이언트) 보고, 문구를 만드는 함수는 직접 부른다.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LOCALE = ROOT / "src" / "seller_console" / "locale" / "en"

#: 판매자 화면에 나오면 안 되는 진단 표기(수집한 상품 편집 화면의 「가져온 항목 보기」 접힘).
_DIAG_WORDS = ("Tier1", "DOM 폴백", "API 인터셉트", "최고점", "페이지 진단", "셀렉터", "lazy", "HTTP 200",
               "리다이렉트", "페이지 오류", "수집 로그", "핵심 필드")

_EXTRA = {
    "title": "随行盾", "price": "24", "currency": "CNY", "images": ["https://img.example/a.jpg"],
    "tier1_diag": {"used": False, "cause": "no_api_response", "topScore": 1},
    "translate_error": "deepl:HTTP 429 quota",
    "translation_attempts": [{"provider": "mymemory", "ok": False, "error": "HTTP 429"},
                             {"provider": "deepl", "ok": False, "error": "HTTP 456"}],
    "page_diag": {"url": "https://detail.tmall.com/item.htm?id=1", "wall": "로그인·검증 요소 발견",
                  "nav": {"status": 200, "redirects": 2, "requested": "https://item.taobao.com/item.htm?id=1"},
                  "lazy": {"total": 4, "pending": 3}, "sel": {"gallery": 0, "detail": 2, "options": 0},
                  "errors": ["TypeError: x is undefined"]},
}


def _client(uid, role="seller"):
    from src.order_webhook import app
    c = app.test_client()
    with c.session_transaction() as s:
        s.update(user_id=uid, user_email=f"{uid}@example.com", user_role=role)
    return c


def _editor(monkeypatch, role, extra=None, item_id="r5-1", uid="r5-pages"):
    """수집한 상품 편집 화면을 그 사람(판매자·관리자)의 눈으로 그린다."""
    from src.seller_console import views as v
    extra = dict(_EXTRA if extra is None else extra)
    row = {"id": item_id, "url": "https://detail.tmall.com/item.htm?id=1", "title": extra.get("title", ""),
           "extra_json": json.dumps(extra, ensure_ascii=False), "seller_id": "r5-pages",
           "created_at": "2026-12-30T00:00:00+00:00", "price": extra.get("price", ""), "currency": "CNY",
           "status": "ok", "source": "extension", "domain": "detail.tmall.com"}
    monkeypatch.setattr(v, "_get_owned_item", lambda _id: dict(row), raising=False)
    r = _client(uid, role).get(f"/seller/collect/preview/{item_id}")
    assert r.status_code == 200
    return r.get_data(as_text=True)


def _log_block(html):
    """「가져온 항목 보기」 접힘 한 덩어리(요약 줄부터 닫는 태그까지)."""
    i = html.index("가져온 항목 보기")
    start = html.rfind("<details", 0, i)
    return html[start:html.index("</details>", i)]


# ── 수집한 상품 편집 화면: 접힘 안의 진단 ───────────────────────────────────────────
def test_seller_sees_what_to_do_not_the_measurements(monkeypatch):
    block = _log_block(_editor(monkeypatch, "seller"))
    for word in _DIAG_WORDS:
        assert word not in block, word
    assert 'data-role="page-diag"' not in block and 'data-role="field-source"' not in block
    assert "no_api_response" not in block and "TypeError" not in block and "item.taobao.com" not in block
    # 잰 값 대신 할 일 한 줄씩
    seller = block.split('data-role="page-diag-seller"', 1)[1]
    assert "이 쇼핑몰은 로그인해야 상품이 보여요. 로그인한 뒤 고가수집기로 다시 수집해 주세요." in seller
    assert "사진 일부가 아직 안 떠 있었어요. 화면을 끝까지 내린 뒤 다시 수집해 주세요." in seller
    assert 'title="필수 항목"' in block and "* 필수 항목" in block


def test_admin_still_gets_the_raw_diagnosis(monkeypatch):
    block = _log_block(_editor(monkeypatch, "admin"))
    assert "Tier1 미동작" in block and "no_api_response" in block
    assert 'data-role="page-diag"' in block and "HTTP 200" in block and "리다이렉트 2회" in block
    assert 'data-role="field-source"' in block and 'data-role="page-diag-seller"' not in block


def test_owner_whose_login_role_is_seller_still_gets_the_raw_diagnosis(monkeypatch):
    """관리자 판정은 화면 공통 값(`is_admin`) 하나다 — 로그인 역할이 seller로 적힌 오너(메일·정본 id로 관리자)도
    진단을 본다. 같은 역할의 보통 판매자에게는 그대로 안 보인다."""
    from src.auth import admin_resolver
    monkeypatch.setattr(admin_resolver, "is_admin_session",
                        lambda sess: (sess.get("user_id") == "r5-owner", "test"))
    block = _log_block(_editor(monkeypatch, "seller", uid="r5-owner"))
    assert "Tier1 미동작" in block and "no_api_response" in block
    assert 'data-role="page-diag"' in block and 'data-role="field-source"' in block
    assert 'data-role="page-diag-seller"' not in block
    plain = _log_block(_editor(monkeypatch, "seller"))
    assert 'data-role="page-diag"' not in plain and 'data-role="field-source"' not in plain and "Tier1" not in plain


def test_seller_is_told_when_the_product_page_did_not_open(monkeypatch):
    """열리지 않은 상품 페이지 — 숫자는 감추되 할 일은 남긴다. 로그인 화면이면 로그인 안내 한 줄만."""
    gone = dict(_EXTRA, page_diag={"url": "https://detail.tmall.com/item.htm?id=1", "wall": "",
                                   "nav": {"status": 404, "redirects": 0}, "lazy": {"total": 0, "pending": 0},
                                   "sel": {}, "errors": []})
    block = _log_block(_editor(monkeypatch, "seller", gone))
    seller = block.split('data-role="page-diag-seller"', 1)[1]
    assert "상품 페이지가 제대로 열리지 않았어요. 「원본 페이지」를 눌러 상품이 아직 있는지 확인한 뒤 다시 수집해 주세요." in seller
    assert "404" not in seller and "HTTP" not in block
    walled = dict(_EXTRA, page_diag=dict(_EXTRA["page_diag"], nav={"status": 403, "redirects": 0}))
    block = _log_block(_editor(monkeypatch, "seller", walled))
    assert "이 쇼핑몰은 로그인해야 상품이 보여요." in block and 'data-role="page-diag-seller-unopened"' not in block
    unknown = dict(_EXTRA, page_diag={"url": "", "wall": "", "nav": {"status": None, "redirects": 0}})
    assert 'data-role="page-diag-seller"' not in _log_block(_editor(monkeypatch, "seller", unknown))


def test_seller_without_wall_or_unloaded_photos_gets_no_extra_line(monkeypatch):
    extra = dict(_EXTRA, page_diag={"url": "https://detail.tmall.com/item.htm?id=1", "wall": "",
                                    "nav": {"status": 200, "redirects": 0}, "lazy": {"total": 4, "pending": 0},
                                    "sel": {"detail": 2}, "errors": []})
    block = _log_block(_editor(monkeypatch, "seller", extra))
    assert 'data-role="page-diag-seller"' not in block and 'data-role="page-diag"' not in block


def test_status_line_says_what_is_missing_and_what_to_do(monkeypatch):
    partial = _editor(monkeypatch, "seller", {"title": "책상", "price": "", "images": ["https://img.example/a.jpg"],
                                              "description": "원목 책상입니다. " * 6})
    assert "일부만 가져왔어요 — 가격 정보가 없어요. 다시 수집하거나 직접 넣어 주세요." in partial
    assert "부분 수집 —" not in partial and "누락</span>" not in partial
    failed = _editor(monkeypatch, "seller", {"title": "책상", "price": "", "images": []})
    assert "수집하지 못했어요 — 가격과 사진을 읽지 못했어요. 상품 상세 화면에서 다시 수집해 주세요." in failed
    assert "추출 실패 —" not in failed and "수집 실패 —" not in failed and "핵심 정보(가격·갤러리)" not in failed


# ── 빠진 항목 사유(한 곳에서 만든다) ────────────────────────────────────────────────
def test_missing_reasons_are_in_seller_words():
    from src.collectors.collect_status import clean_page_diag, compute_collect_status, field_reason
    assert field_reason("images", clean_page_diag({"lazy": {"total": 5, "pending": 2}})) == \
        "사진 2장이 아직 안 떠 있었어요. 화면을 끝까지 내린 뒤 다시 수집해 주세요."
    slot = {"images": "사진", "detail": "상세 사진", "options": "옵션"}
    grp = {"images": "gallery", "detail": "detail", "options": "options"}
    for key, name in slot.items():
        assert field_reason(key, clean_page_diag({"sel": {grp[key]: 0}})) == \
            f"이 페이지에서 {name} 자리를 찾지 못했어요. 상품 상세 화면에서 다시 수집해 주세요."
        assert field_reason(key, clean_page_diag({"sel": {grp[key]: 3}})) == \
            "페이지에는 있는데 읽지 못했어요. 다시 수집해 보시고, 계속되면 직접 넣어 주세요."
    assert field_reason("reviews", clean_page_diag({"sel": {"detail": 1}})) == \
        "왜 빠졌는지 확인하지 못했어요. 다시 수집하거나 직접 넣어 주세요."
    every = [field_reason(k, clean_page_diag(d)) for k in ("images", "detail", "options", "reviews")
             for d in ({"lazy": {"total": 3, "pending": 1}}, {"sel": {"gallery": 0, "detail": 0, "options": 0}},
                       {"sel": {"gallery": 2, "detail": 2, "options": 2}}, {"nav": {"redirects": 1}})]
    for line in every:
        assert not re.search(r"lazy|셀렉터|gallery|detail|options|추출|진단값|사유 미상", line), line
    st = compute_collect_status({"title": "x"})
    assert st["status"] == "실패" and st["cause"] == "가격과 사진을 읽지 못했어요. 상품 상세 화면에서 다시 수집해 주세요."


def test_reason_lines_have_english_and_no_stale_keys():
    from src.collectors.collect_status import clean_page_diag, field_reason
    from src.seller_console import i18n
    cat = json.loads((LOCALE / "manual_collect.json").read_text(encoding="utf-8"))
    fixed = [field_reason("images", clean_page_diag({"sel": {"gallery": 0}})),
             field_reason("detail", clean_page_diag({"sel": {"detail": 0}})),
             field_reason("options", clean_page_diag({"sel": {"options": 0}})),
             field_reason("detail", clean_page_diag({"sel": {"detail": 2}})),
             field_reason("reviews", clean_page_diag({"nav": {"redirects": 1}}))]
    for ko in fixed:
        en = i18n._en_of(cat[ko])
        assert en and not re.search(r"[가-힣'\"\\<>]", en), (ko, en)
    assert "사진 {count}장이 아직 안 떠 있었어요. 화면을 끝까지 내린 뒤 다시 수집해 주세요." in cat
    assert not any(re.search(r"lazy 미로딩|셀렉터 없음|자리는 있음|사유 미상 — 진단값", k) for k in cat)


# ── 번역 실패 ───────────────────────────────────────────────────────────────────
def test_translate_failure_tells_the_seller_what_to_do(monkeypatch):
    html = _editor(monkeypatch, "seller")
    line = html.split('data-role="translate-failed">', 1)[1].split("</div>", 1)[0]
    assert "한국어로 번역하지 못했어요. 잠시 뒤 「다시 번역」을 눌러 주세요. 계속 안 되면 제목과 설명을 직접 적어 주세요." in line
    assert "다시 번역</button>" in line
    for word in ("deepl", "mymemory", "HTTP", "체인", "폴백", "프로바이더", "quota"):
        assert word not in line, word
    assert "체인 2단 시도" not in html and "번역 실패 — deepl" not in html
    admin = _editor(monkeypatch, "admin")
    assert "번역 실패 — deepl:HTTP 429 quota" in admin and "체인 2단 시도" in admin


# ── 편집 화면의 알림 문구(스크립트가 그리는 것) ─────────────────────────────────────
def test_editor_messages_drop_keys_codes_and_raw_bodies(monkeypatch):
    html = _editor(monkeypatch, "seller")
    for gone in ("AI 키", "모델명·키 유효성", "키 설정 시", "AI 상세 생성 오류", "AI 상세 생성 실패", "구조화했어요",
                 "쿠팡 응답 HTTP", "원문: ${String(d.body)", "쿠팡에 묻지 못했어요", "도달 ${r.reach_ms}", "도달 불가", ">CDN<",
                 "외부 미공개", "저장소 연결이 필요", "개 필드</span>", "갱신됐어요 · "):
        assert gone not in html, gone
    for shown in ("지금은 AI가 글을 다듬지 못해 수집한 정보만 정리해 넣었어요. 잠시 뒤 다시 눌러 주세요.",
                  "수집한 정보(제목·옵션·상세)만 정리해 넣었어요. 필요한 부분은 직접 고쳐 주세요.",
                  "pcToast('상세 설명을 만들지 못했어요. 잠시 뒤 다시 눌러 주세요.', 'error')",
                  "쿠팡에 올린 상품을 읽지 못했어요.",
                  "잠시 뒤 다시 눌러 주세요. 계속되면 쿠팡 판매자센터에서 상품 상태를 확인해 주세요.",
                  "쿠팡에서 심사 상태를 받아오지 못했어요 — 잠시 뒤 다시 확인해 주세요",
                  "지금 이 마켓에 연결되지 않아요 — 잠시 뒤 다시 확인해 주세요",
                  "마켓에 못 보내는 사진",
                  "이 사진은 아직 마켓이 가져갈 수 없어요. 「다시 번역」을 누르거나 원본 사진을 써 주세요.",
                  "새로 가져왔어요 · 바뀐 항목 "):
        assert shown in html, shown
    # 원문은 화면이 아니라 개발자 도구로만
    assert "console.warn('coupang live-fix'" in html and "console.warn('ai draft'" in html


# ── 메뉴: 「링크 진단」은 관리자 화면 ───────────────────────────────────────────────
def test_link_diagnostics_is_not_in_the_seller_menu():
    from src.seller_console.nav import tree

    def hrefs(**kw):
        return [it["href"] for g in tree("/seller/dashboard", **kw) for it in g["items"]]

    for lang in ("ko", "en"):
        assert "/seller/collect/link-diag" not in hrefs(lang=lang, advanced=True, owner_ok=True, shared=True)
    assert "/seller/collect/link-diag" in hrefs(is_admin=True, advanced=True)
    html = _client("r5-nav").get("/seller/dashboard").get_data(as_text=True)
    assert "/seller/collect/link-diag" not in html


# ── 북마클릿 ────────────────────────────────────────────────────────────────────
def test_bookmarklet_test_page_is_in_plain_words():
    r = _client("r5-bm").get("/seller/bookmarklet/testpage")
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    body = re.sub(r"//[^\n]*|<!--.*?-->|\{#.*?#\}", "", html, flags=re.S)
    for gone in ("토스트", "전송 결과", "셀러 콘솔", "초록 판정", "작동 확인 완료"):
        assert gone not in body, gone
    assert "화면 오른쪽 아래에 <b>‘수집 완료’ 알림</b>이 뜨고" in html and "잘 설치된 거예요." in html
    assert "안내가 그대로면 설치가 안 된 거예요 — 고가브릿지의 북마클릿 화면에서 ‘아이콘 없이 빠른 설치’로 다시 해 보세요." in html
    assert "markOk('잘 설치됐어요 — 수집 완료 알림을 확인했어요.')" in html
    assert "markOk('북마클릿이 눌렸어요. 지금 상태: ' + (txt || '수집 중'))" in html


def test_bookmarklet_page_uses_one_name_and_plain_failures():
    r = _client("r5-bm").get("/seller/bookmarklet")
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    # 적어 넣을 이름은 안내 줄 한 곳에만 적는다 — 복사한 뒤 안내는 그 줄을 가리킨다(같은 표시를 또 그리지 않는다).
    assert html.count("이름 <strong>⚡고가수집</strong> → 저장") == 1 and html.count("⚡") == 2
    assert "이름은 <strong>아래 2번에 적힌 그대로</strong> → 저장." in html
    assert "이름 <strong>고가수집기</strong>" not in html
    for gone in ("pcToast('실패: '", "pcToast('발급 실패: '", "어떤 필드가", "정직하게 표시", "<code>javascript:</code>"):
        assert gone not in html, gone
    assert "pcToast('코드를 복사하지 못했어요. 잠시 뒤 다시 눌러 주세요.', 'error')" in html
    assert "pcToast('파일을 만들지 못했어요. 잠시 뒤 다시 눌러 주세요.', 'error')" in html
    assert "<strong>일부만 담겼으면</strong> 빠진 항목을 수집한 상품 화면에서 알려 드려요." in html
    assert "크롬 버전에 따라 이 북마크를 못 가져오기도 해요." in html
    assert "크롬이 앞부분을 지워서 작동하지 않아요." in html


# ── 요금제: 결제 시험 중 안내 ───────────────────────────────────────────────────────
def test_billing_notice_while_payments_are_being_tested(monkeypatch):
    monkeypatch.setenv("TOSS_CLIENT_KEY", "test_ck_x")
    monkeypatch.setenv("TOSS_SECRET_KEY", "test_sk_x")
    ko = "<strong>지금은 결제를 시험하는 중이에요.</strong> 결제창이 떠도 돈이 나가지 않고 요금제도 바뀌지 않아요. 정식 결제가 열리면 이 화면에서 알려 드릴게요."
    html = _client("r5-bill").get("/seller/billing").get_data(as_text=True)
    note = html.split("data-pay-test-mode", 1)[1].split("</div>", 1)[0]
    assert ko in note
    for gone in ("테스트 키", "테스트 결제 모드", "토스페이먼츠"):
        assert gone not in note, gone
    pairs = json.loads((LOCALE / "billing.json").read_text(encoding="utf-8"), object_pairs_hook=list)
    keys = [k for k, _ in pairs]
    assert keys.count(ko) == 1 and len(keys) == len(set(keys))
    assert not any("테스트 결제 모드" in k for k in keys)
    en = dict(pairs)[ko]
    assert en.startswith("<strong>Payments are being tested right now.</strong>") and "key" not in en.lower()
    assert not re.search(r"[가-힣'\"\\]", en) and not re.search(r"[<>]", re.sub(r"</?strong>", "", en))
    c = _client("r5-bill-en")
    c.set_cookie("kgp_lang", "en")
    en_html = c.get("/seller/billing").get_data(as_text=True)
    if "data-pay-test-mode" in en_html and "Plans" in en_html:
        assert en in en_html.split("data-pay-test-mode", 1)[1].split("</div>", 1)[0]


# ── 일괄 등록: 마켓 고르기 ──────────────────────────────────────────────────────────
def _upload_markets(markets):
    from src.order_webhook import app
    with app.test_request_context("/seller/collect/history"):
        return app.jinja_env.get_template("collect_upload_markets.html").render(upload_markets=markets)


def test_bulk_upload_market_picker_says_connect_and_where():
    empty = _upload_markets([])
    assert '연결된 마켓이 없어요. <a href="/seller/markets">「마켓 연결」</a>에서 먼저 연결해 주세요.' in empty
    assert "연동" not in empty
    pending = _upload_markets([{"code": "smartstore", "label": "스마트스토어", "pending": True,
                                "pending_note": "지금은 올릴 수 없어요"}])
    assert "style=" not in pending and "연동" not in pending
    assert "market-tile-pending" in pending and "market-pending-note" in pending
    assert 'data-role="ss-pending-note"' in pending and "지금은 올릴 수 없어요" in pending
    assert 'data-role="no-upload-market"' in pending                 # 고를 수 있는 마켓이 하나도 없다
    # 연결은 돼 있는데 지금 못 올리는 마켓뿐이면 「연결된 마켓이 없다」고 하지 않는다
    held = _upload_markets([{"code": "smartstore", "label": "스마트스토어", "pending": True, "connected": True,
                             "pending_note": "승인 상태를 확인해 주세요"},
                            {"code": "coupang", "label": "쿠팡", "pending": True, "connected": False,
                             "pending_note": "마켓 연결을 확인해 주세요"}])
    assert "연결된 마켓이 없어요" not in held and held.count('data-role="no-upload-market"') == 1
    assert "지금 올릴 수 있는 마켓이 없어요. 위 마켓에 적힌 안내를 확인해 주세요." in held
    unconnected = _upload_markets([{"code": "coupang", "label": "쿠팡", "pending": True, "connected": False,
                                    "pending_note": "마켓 연결을 확인해 주세요"}])
    assert "연결된 마켓이 없어요." in unconnected and unconnected.count('data-role="no-upload-market"') == 1
    ready = _upload_markets([{"code": "coupang", "label": "쿠팡", "pending": False}])
    assert 'id="bm_coupang"' in ready and 'data-role="no-upload-market"' not in ready and "style=" not in ready
    css = (ROOT / "src" / "static" / "app.css").read_text(encoding="utf-8")
    assert re.search(r"\.market-tile\.market-tile-pending\s*\{[^}]*cursor:\s*not-allowed", css)
    rule = re.search(r"\.market-tile \.market-pending-note\s*\{([^}]*)\}", css)
    assert rule and "var(--warn)" in rule.group(1) and "#" not in rule.group(1)
    # 관련 규칙 옆에 둔다(파일 끝에 덧붙이지 않는다)
    assert css.index(".market-tile.market-tile-off:hover") < css.index(".market-tile.market-tile-pending") \
        < css.index(".market-tile .market-tile-connect")


def test_collected_list_says_connected_markets():
    r = _client("r5-hist").get("/seller/collect/history")
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert "연결된 마켓을 확인하고 있어요." in html and "연동된 마켓을 확인" not in html
