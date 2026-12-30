"""tests/test_audit_p2b_1230.py — 12-30 화면 점검 P2 Batch 2B, 수집·상품 묶음(26건: 5~30번).

화면 글·클래스는 템플릿을 읽어 박고, 파이썬이 만드는 문장은 함수를 불러 박는다(소스를 글로 읽지 않는다).
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
TPL = ROOT / "src/seller_console/templates"
LOCALE = ROOT / "src/seller_console/locale/en"
CSS = (ROOT / "src/static/app.css").read_text(encoding="utf-8")


def _t(name: str) -> str:
    return (TPL / name).read_text(encoding="utf-8")


@pytest.fixture
def client():
    from src.order_webhook import app
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


# ── 수집한 상품(목록) ────────────────────────────────────────────────────────

def test_history_filter_search_has_its_own_row():                      # 5
    h = _t("collect_history.html")
    box = h[h.index('placeholder="제목·쇼핑몰·주소"') - 400:h.index('placeholder="제목·쇼핑몰·주소"')]
    assert '<div class="col-12">' in box and 'col-12 col-md"' not in box


def test_history_category_modal_and_sheet_speak_plainly():             # 10 · 11
    h = _t("collect_history.html")
    assert "마켓마다 알맞은 카테고리로 자동 연결돼요." in h
    assert "매핑합니다" not in h and "({{ c.code }})" not in h
    assert '<option value="{{ c.code }}">{{ c.label }}</option>' in h
    assert "이 쇼핑몰은 목록에서 바로 다시 가져올 수 없어요. 상품을 열어 「원본에서 다시 수집」을 눌러 주세요." in h   # 12-30 사용성 38: 단추가 있는 곳을 적는다
    assert "이 쇼핑몰은 폰에서 다시 가져올 수 없어요. PC 크롬에서 상품을 열어 「원본에서 다시 수집」을 눌러 주세요." in h
    assert ">상품 열기</a>" in h and "카드 열기" not in h and "서버가 다시 읽지" not in h


def test_screen_is_called_collected_products_everywhere():             # 12
    h = _t("collect_history.html")
    visible = re.sub(r"//[^\n]*|\{#.*?#\}", "", h, flags=re.S)
    assert "수집 이력" not in visible
    assert "필터를 바꾸거나 풀면 수집한 상품 전체를 다시 볼 수 있어요." in h and "초기화하면" not in h and "수집한 상품에서만 지워지며" in h
    assert "runBulkStatus('ok')\"><i class=\"bi bi-check-lg\"></i> 목록에 두기</button>" in h
    for name in ("word_rules.html", "sourcing_monitor.html", "sourcing.html"):
        assert "수집 이력" not in _t(name), name
    assert "수집한 상품으로" in _t("word_rules.html")
    s = _t("sourcing.html")
    assert "<strong>수집한 상품</strong>에 저장합니다." in s and "수집한 상품에서 보기" in s


def test_excel_upload_rejects_non_excel_without_internal_error_text():  # 13
    from src.seller_console.collect_excel import parse_workbook
    rows, errors, _flag = parse_workbook(b"this is not a zip")
    assert rows == [] and len(errors) == 1 and errors[0]["row"] == 0
    assert errors[0]["reason"] == "엑셀 파일(.xlsx)이 아니에요. 「템플릿」으로 받은 파일에 적어서 올려 주세요."
    assert "zip" not in errors[0]["reason"]
    h = _t("collect_history.html")
    assert "${e.row ? e.row + '행: ' : ''}${_esc(e.reason)}" in h and "${e.row}행:" not in h


def test_extension_banner_is_not_offered_on_a_phone():                 # 27
    h = _t("collect_history.html")
    at = h.index("function paint(installed)")
    body = h[at:at + 500]
    assert re.search(r"if \(!installed\) \{\s*if \(window\.matchMedia\('\(max-width: 767\.98px\)'\)\.matches\) "
                     r"\{ el\.classList\.add\('d-none'\); return; \}", body)


def test_small_text_links_have_the_tap_class():                        # 28
    assert re.search(r"\.kgp-tap\s*\{[^}]*min-height:\s*var\(--touch-min\)", CSS)
    h = _t("collect_history.html")
    assert '<a class="kgp-tap" href="/seller/collect/history?discarded=1&days=3650"' in h
    assert '<a class="kgp-tap" href="?status=archived&amp;days=all">보관한 상품 보기</a>' in h
    assert 'class="small text-muted text-decoration-none kgp-tap" href="/seller/collect/export-template"' in h
    s = _t("sourcing.html")
    for href in ("/seller/manual-collect", "/seller/extension", "/seller/bookmarklet"):
        assert f'<a class="sh-link kgp-tap" href="{href}">' in s, href
    assert '<a class="kgp-tap" href="/seller/me/tokens">연결 확인</a>' in _t("media_queue.html")
    assert 'class="text-decoration-none text-muted small kgp-tap">← 수집한 상품으로 돌아가기</a>' in _t("collect_preview.html")
    assert '<a class="kgp-tap" href="/seller/settings">기본 등록 마켓 바꾸기</a>' in _t("_m5_flow.html")


# ── 상품 편집(서랍) ──────────────────────────────────────────────────────────

def test_editor_uses_one_word_for_market_connection():                 # 6
    p = _t("collect_preview.html")
    assert "연결된 마켓 {{ okcnt }}/{{ total }}" in p and "키 설정 {{ okcnt }}" not in p
    assert "키 설정됨" not in p and "미설정</a>" not in p
    assert p.count('<i class="bi bi-check-circle"></i> 연결됨</span>') == 2
    # 12-30 사용성 32: 연결 안 된 타일은 체크 칸이 없고, 상태(연결 안 됨)와 갈 곳(연결하기)을 따로 적는다.
    assert '<i class="bi bi-x-circle"></i> 연결 안 됨</span>' in p and 'class="market-tile-connect">연결하기</a>' in p
    m5 = _t("_m5_flow.html")
    assert "연결 안 됨" in m5 and "연동 안 됨" not in m5


def test_editor_collect_status_line_is_plain():                        # 7
    p = _t("collect_preview.html")
    assert "가져왔어요 — {{ collect_status.missing|join('·') }} 정보는 없어요" in p
    assert "({{ collect_status.total }}개 중 {{ collect_status.filled }}개) · 가져온 항목 보기" in p
    assert "은(는) 없음" not in p and "수집 로그 보기" not in p
    from src.collectors.collect_status import field_reason
    assert field_reason("detail", None) == "왜 없는지는 확인하지 못했어요"
    cat = json.loads((LOCALE / "manual_collect.json").read_text(encoding="utf-8"))
    assert cat["왜 없는지는 확인하지 못했어요"] == "We could not confirm why it is missing"
    assert not any(k.startswith("사유 미상 — 이 수집엔") for k in cat)


def test_editor_drops_developer_words():                               # 8
    p = _t("collect_preview.html")
    assert "{% if _s and _s.src %}" in p.splitlines()[4]               # 출처가 없으면 배지를 안 그린다
    for gone in ("기본값(실시간 연결 전)", "저장소 미연결", "배포 시 유실", "고급: 이미지 URL", "리뷰 0건 수신",
                 "마켓 전송 미리보기", "카테고리로 매핑됩니다"):
        assert gone not in p, gone
    for kept in ("기본 환율 — 오늘 환율을 아직 못 받았어요", "번역한 사진을 오래 보관하지 못할 수 있어요. 고객센터에 알려 주세요.",
                 "사진 주소 직접 고치기", "이 상품 페이지에서 리뷰·평점을 찾지 못했어요",
                 "마켓에 올라갈 설명 미리보기 — 한국어만", "(마켓마다 알맞은 카테고리로 자동 연결돼요)"):
        assert kept in p, kept


def test_editor_register_action_has_one_name():                        # 9
    p = _t("collect_preview.html")
    assert re.search(r'data-etab="upload" onclick="kgpEtab\(\'upload\'\)"><i class="bi bi-box-arrow-up-right"></i> 마켓에 등록</button>', p)
    assert "등록할 마켓 고르기" not in p and "</i> 업로드</button>" not in p
    assert "등록할 마켓 고르기" in _t("manual_collect.html")            # 다른 화면은 그대로


def test_photo_check_off_reason_has_no_env_name(monkeypatch):          # 30
    from src.services import coupang_image_check as cic
    monkeypatch.setenv("COUPANG_IMAGE_CHECK", "0")
    for got in (cic.check_url("https://img.example/a.jpg"), cic.start_check("https://img.example/a.jpg")):
        assert got["state"] == "unknown" and got["why"] == "사진 글자 검사를 지금은 하지 않아요"
    assert cic.auto_rep_pick({"images": []})["why"] == "사진 글자 검사를 지금은 하지 않아요"


# ── 이미지 점검 · 번역 점검 · 수집 실패 문장 ─────────────────────────────────

def test_audit_screens_hide_internals_from_sellers():                  # 14
    from src.seller_console import views
    assert views._IMAGE_AUDIT_LABEL == {"A": "목록에서만 담음 — 사진을 아직 못 가져왔어요", "B": "사진 가져오기가 막혔어요",
                                        "C": "사진이 1장뿐이에요", "D": "정상(사진 2장 이상)"}
    ta = _t("translate_audit.html")
    assert "환경변수" not in ta and "q.env" not in ta and "번역기 큐" not in ta and "카테고리 메타 캐시" not in ta
    assert "<strong>자동 번역 대기</strong>" in ta and "쿠팡 카테고리 정보를 다시 받아야 해요" in ta
    ia = _t("image_audit.html")
    assert '{% if is_admin %}<p class="small text-muted mb-2">글자 면적비 = ' in ia
    assert 'href="/seller/collect/image-audit"' in _t("collect_history.html")   # 들어가는 길은 그대로


def test_collect_fail_sentence_and_its_catalog_key():                  # 15
    from src.collectors.fail_reason import fail_message
    from src.seller_console import i18n
    msg = fail_message("https://www.example-shop.com/p/1")
    assert msg == ("www.example-shop.com에서 상품 정보를 읽지 못했어요 — 로그인이 필요하거나 자동으로 읽을 수 없게 막아 둔 쇼핑몰이에요. "
                   "PC 크롬에서 그 상품 페이지를 열고 고가수집기 버튼을 눌러 주세요.")   # 12-30 사용성 2차 12: 할 수 있는 일 하나만
    assert "봇" not in msg and "메타" not in msg
    cat = json.loads((LOCALE / "manual_collect.json").read_text(encoding="utf-8"))
    key = msg.replace("www.example-shop.com", "{who}", 1)
    assert key in cat and "{who}" in cat[key] and not re.search(r"[가-힣]", cat[key])
    assert not any("로그인·봇 차단이거나" in k for k in cat)
    en = i18n._msg_en(msg, ["manual_collect"])
    assert en.startswith("Could not read product details from www.example-shop.com") and not re.search(r"[가-힣]", en)


# ── 상품 찾기 · 소싱처 변동 · 검색어 흐름 ────────────────────────────────────

def test_sourcing_search_and_names():                                  # 16 · 17 · 20(링크)
    s = _t("sourcing.html")
    assert re.search(r'<input id="keywordInput" class="form-control" name="keyword"[^>]*\brequired>', s)
    assert '<a class="sh-link sh-link-quiet" href="/seller/sourcing/monitor">소싱처 가격·품절 변동</a>' in s
    assert '<a class="sh-link" href="/seller/listing/ai-create">AI 상품 설명 작성</a>' in s
    assert '<label class="sh-label" for="quickCollectUrl">상품 페이지 주소</label>' in s
    assert 'placeholder="예: example.com"' in s
    for gone in ("소싱처 변동 알림", "주소(URL 붙여넣기)", "example.com 또는 URL", "소싱처 등록소(내 소싱처)", "AI 상품등록"):
        assert gone not in s, gone


def test_monitor_title_and_honest_unknown(client):                     # 17 · 18
    m = _t("sourcing_monitor.html")
    assert "{% block title %}소싱처 가격·품절 변동{% endblock %}" in m
    assert "자동으로 읽을 수 없는 쇼핑몰(로그인이 필요한 곳 등)은 <em>‘확인 불가’</em>로 표시해요." in m
    for gone in ("소싱처 변화 모니터링", "봇 차단", "판매 재개", "오늘 누를 것", "서버가"):
        assert gone not in m, gone
    from src.seller_console import views

    class _Sp:
        price = None
        in_stock = None
        options = []
        title = ""
    with patch("src.collectors.universal_scraper.UniversalScraper") as scraper:
        scraper.return_value.fetch.return_value = _Sp()
        mon = views._check_source_change({"id": "m-1", "url": "https://shop.example/p/1", "price": "100", "extra_json": "{}"})
    assert mon["summary"] == "확인 불가 (쇼핑몰이 자동 확인을 막았거나 연결이 끊겼어요)"


def test_keywords_screen_matches_its_menu_name(client):                # 19
    html = client.get("/seller/keywords").get_data(as_text=True)
    assert '<h1 class="h4 mb-0 fw-bold">검색어 흐름</h1>' in html and "키워드 분석" not in html


# ── AI 상품 설명 작성 · 마켓에 올린 상품 · 등록 기록 ─────────────────────────

def test_ai_create_names_and_empty_market_line():                      # 20
    a = _t("ai_listing_create.html")
    assert "{% block title %}AI 상품 설명 작성" in a and "AI 상품등록" not in a
    assert "스토어" not in a and "가격 모드" not in a and "일일 한도" not in a
    assert "연결된 마켓이 없어요." in a and "가격 정하는 방법</label>" in a and "하루 {{ max_daily }}건까지" in a
    assert a.count("등록할 마켓을 선택해 주세요.") == 2 and "마켓을 추가했어요. 다시 분석해 주세요." in a
    loop = a[a.index("{% for market in all_markets %}"):]
    loop = loop[:loop.index("{% endfor %}")]
    assert '{% else %}' in loop and '<span class="text-muted small">연결된 마켓이 없어요</span>' in loop


def test_catalog_title_and_empty_state():                              # 21
    c = _t("catalog.html")
    assert "{% block title %}마켓에 올린 상품" in c and "상품 카탈로그" not in c
    assert '<a href="/seller/collect" class="btn btn-primary btn-sm">상품 수집하기</a>' in c
    assert '<a href="/seller/listing/ai-create" class="btn btn-ghost btn-sm">AI 상품 설명 작성</a>' in c
    assert "<strong>무엇을:</strong> 첫 상품 1개를 마켓에 올려 보세요." in c
    assert "<strong>왜:</strong> 상품이 있어야 주문과 매출이 쌓여요." in c and "<strong>어떻게:</strong>" in c


def test_listing_history_names_and_first_visit_text(client):           # 23
    lh = _t("listing_history.html")
    assert "{% block title %}등록 기록{% endblock %}" in lh and "마켓 등록 이력" not in lh and "스토어" not in lh
    assert '<option value="">전체 마켓</option>' in lh and 'name="store" id="lhStore"' in lh and 'for="lhStore">마켓</label>' in lh


def test_listing_history_empty_text_tells_first_visit_from_no_match(client, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from src.seller_console import my_listings, views
    first_visit = "아직 마켓에 올린 기록이 없어요. 「수집한 상품」에서 마켓에 올려 보세요."
    no_match = "조건에 맞는 등록 기록이 없어요."
    clear = '<a class="btn btn-ghost btn-sm" href="/seller/listing/history?days=0">조건 풀고 전체 보기</a>'
    rows = []
    monkeypatch.setattr(views, "_sourcing_require_admin", lambda: None)
    monkeypatch.setattr(views, "_my_listings", lambda **k: [dict(r) for r in rows])
    monkeypatch.setattr(my_listings, "failures", lambda *a, **k: [])
    get = lambda q="": client.get("/seller/listing/history" + q).get_data(as_text=True)
    for q in ("", "?state=rejected", "?days=7", "?search=zzzz"):          # 기록이 정말 0건 — 어떤 조건이든 첫 방문 글
        page = get(q)
        assert first_visit in page and no_match not in page and "조건 풀고 전체 보기" not in page, q
    old = (datetime.now(timezone.utc) - timedelta(days=60)).isoformat()
    rows.append({"at": old, "at_kst": "두 달 전", "store": "coupang", "store_name": "쿠팡", "market": "coupang", "bucket": "live",
                 "title": "P2B 옛 등록 상품", "product_no": "9001", "tone": "success", "word": "판매 중", "reason": "",
                 "sku": "", "product_id": "9001"})
    for q in ("", "?days=7", "?state=rejected", "?days=0&state=rejected", "?days=0&search=zzzz"):   # 기록은 있는데 조건에 안 걸림
        page = get(q)
        assert no_match in page and clear in page and "아직 마켓에 올린 기록이 없어요" not in page, q
    everything = get("?days=0")                                           # 「조건 풀고 전체 보기」가 가는 곳엔 그 기록이 있다
    assert "P2B 옛 등록 상품" in everything and no_match not in everything


# ── 승인 반려 · 금지어 · 이미지 처리 대기 · 수집 가능한 쇼핑몰 ────────────────

def test_reject_watch_names_and_head_does_not_break():                 # 22
    r = _t("reject_watch.html")
    assert "{% block title %}승인 반려{% endblock %}" in r and '<h4 class="mb-0 fw-bold">승인 반려</h4>' in r
    assert "감시 대상이 없어요 — 쿠팡에 올린 상품이 심사 중이면 여기에 나타나요." in r
    assert "</i> 반려 사유 확인</button>" in r and "재등록·삭제 실행은 관리자 승인 뒤</strong>" in r
    for gone in ("반려 감시", "등록 대장", "반려 사유 조회·분류", "오너 승인"):
        assert gone not in re.sub(r"\{#.*?#\}", "", r, flags=re.S), gone
    assert re.search(r"\.rw-page \.op-card-head > strong\s*\{\s*white-space:\s*nowrap;\s*\}", CSS)


def test_word_rules_names_and_phone_row():                             # 24
    w = _t("word_rules.html")
    assert "{% block title %}금지어·단어 바꾸기{% endblock %}" in w and "</i> 금지어·단어 바꾸기</h1>" in w
    assert "치환" not in w and "비우면 삭제" not in w
    assert 'class="btn btn-ghost btn-sm text-nowrap" onclick="addSubRow()"' in w
    assert 'placeholder="바꿀 단어"' in w and "(바꿀 단어를 비우면 지워져요)" in w


def test_media_queue_names_and_next_step():                            # 25
    q = _t("media_queue.html")
    assert "{% block title %}이미지 처리 대기" in q
    for gone in ("토큰", "Cloudinary", "서버 저장본", "이미지·옵션 보강 현황", "저장본 없음"):
        assert gone not in q, gone
    assert '<div class="op-kpi-k">가져오기 막힘</div>' in q and '<div class="op-kpi-k">원본 주소만 있음</div>' in q
    assert "<strong>사진은 쇼핑몰 원본 주소로 보관 중이에요.</strong> 쇼핑몰이 사진을 내리면 다시 담아야 해요." in q
    assert "고가수집기도 <strong>이 계정</strong>으로 연결돼 있어야 같은 목록이 보여요." in q
    assert '<a class="kgp-tap" href="/seller/collect">상품 수집하러 가기</a>' in q


def test_guide_sources_wording_and_badge():                            # 29
    g = _t("guide_sources.html")
    assert "수집 결과를 확인 중인 쇼핑몰" in g and "({{ snapshot_needed|length }}곳)" in g
    assert "확인 중인 마켓" not in g and "추출 지원" not in g and "가져오는 정보" in g
    assert '<span class="pc-badge pc-badge-muted">확인 중</span>' in g
    from src.collectors.sourcing_registry import _coverage_badge
    assert _coverage_badge({})["label"] == "확인 중" and _coverage_badge({"level": "full"})["label"] == "완전 지원"


# ── 폰 「등록하기」 화면 ─────────────────────────────────────────────────────

def test_phone_register_reason_table_text():                           # 26
    m5 = _t("_m5_flow.html")
    assert "[/Missing Coupang API credentials/gi, '쿠팡이 아직 연결되지 않았어요']" in m5
    assert "[/Missing (?:Naver|SmartStore|Smartstore) API credentials/gi, '스마트스토어가 아직 연결되지 않았어요']" in m5
    assert "API 키가 연결돼 있지 않아요" not in m5 and "미해석" not in m5
    assert "번역 안 된 값 ' + d.unresolved" in m5 and "' (번역 안 됨)'" in m5 and "확인 필요한 값" not in m5   # 같은 값은 한 이름


@pytest.mark.skipif(not shutil.which("node"), reason="node 없음")
def test_phone_register_reason_as_the_seller_reads_it():               # 26 — 화면이 실제로 내는 문장
    m5 = _t("_m5_flow.html")
    start = m5.index("  var KO_REASON = [")
    end = m5.index("  function reasonHtml(t)")
    raw = "쿠팡 카테고리 메타 확인 못 함 — 다시 확인 (카테고리 76008 · Missing Coupang API credentials)"
    js = m5[start:end] + "\nprocess.stdout.write(humanReason(" + json.dumps(raw, ensure_ascii=False) + ").text);"
    out = subprocess.run(["node", "-e", js], capture_output=True, timeout=30).stdout.decode("utf-8")
    assert out == "쿠팡 카테고리 기준을 확인하지 못했어요 — 다시 확인 (쿠팡이 아직 연결되지 않았어요)"
    assert "76008" not in out and "API" not in out and "메타" not in out


# ══ 설정·도움말 묶음(21건: 51~71번) ═════════════════════════════════════════════

def _en(name: str) -> dict:
    return json.loads((LOCALE / name).read_text(encoding="utf-8"))


def test_connect_screen_has_no_fake_add_button_and_one_word():        # 51 · 52 · 55
    h = _t("markets_connect.html")
    assert "신규 마켓 연동" not in h and "mcNewMarket" not in h
    assert "tx('연동 가이드')" not in h and "tx('연동 정보 변경')" not in h and "tx('마켓 연동')" not in h
    assert "고정 IP 중계" not in h and "이 주소는 바뀌지 않아요." in h
    note = h.index("버튼만 마켓 사이트가 새 탭으로 열려요")
    assert "{% if _g and _g.official_url %}" in h[note - 200:note]            # 버튼이 없으면 그 버튼 안내도 없다
    cat = _en("markets_connect.json")
    for ko in ("연결 가이드", "한 마켓씩 골라 연결", "쿠팡 연결 전 알아두기", "연결 정보 변경",
               "아직 연결 정보가 없어요. ‘계정 설정’을 눌러 입력해 주세요.",
               "쿠팡 Wing 'API 호출 허용 IP' / 네이버 커머스 '호출 IP 등록'(최대 3개)에 이 주소를 추가하세요. 이 주소는 바뀌지 않아요."):
        assert f"tx('{ko}')" in h or f'tx("{ko}")' in h, ko
        assert cat.get(ko), ko
    assert "신규 마켓 연동" not in cat and "연동 가이드" not in cat


def test_connect_drawer_labels_are_plain_and_translated():            # 55
    from src.seller_console import market_credentials as mc
    labels = [f["label"] for fields in mc.MARKET_CRED_FIELDS.values() for f in fields]
    assert "업체코드 (Vendor ID)" in labels and "연결 키 (선택)" in labels and "접근 토큰 (선택)" not in labels
    assert "인보이스(영수증) 파일 주소 (구매대행)" in labels
    assert not [x for x in labels if "shpss_" in x or "shpat_" in x or "URL" in x]
    cat = _en("markets_connect_server.json")
    assert "사이트 주소" in labels
    for ko in ("업체코드 (Vendor ID)", "인보이스(영수증) 파일 주소 (구매대행)", "사이트 주소"):
        assert cat.get(ko), ko
    assert _en("markets_connect.json").get("연결 키 (선택)")            # 12-31 5차: 「토큰」 대신 「연결 키」 — 같은 화면의 사전에 있다


def test_empty_after_sales_number_is_not_reported_as_saved(client, monkeypatch):   # 53
    from src.seller_console import views
    from src.uploaders import naver_as
    monkeypatch.setattr(naver_as, "save", lambda *a, **k: None)
    rows = [{"account": naver_as.DEFAULT, "label": "내 스토어", "value": "", "source": "없음"}]
    monkeypatch.setattr(views, "_naver_as_rows", lambda: [dict(r) for r in rows])
    monkeypatch.setattr(views, "_shared_markets", lambda: False)
    post = lambda v: client.post("/seller/markets/naver-as", json={"values": {naver_as.DEFAULT: v}}).get_json()
    empty = post("")
    assert empty["ok"] is False and empty["error"] == "번호가 비어 있어요. 번호를 넣고 저장해 주세요." and "message" not in empty
    rows[0].update(value="02-000-0000", source="설정")
    assert post("02-000-0000")["message"] == "A/S 전화번호를 저장했어요."
    assert "번호가 비어 있어요. 번호를 넣고 저장해 주세요." in _en("markets_connect_server.json")


def test_after_sales_save_decides_before_saving_and_says_what_happened(client, monkeypatch):   # 53 후속
    from src.seller_console import views
    from src.uploaders import naver_as
    env = {"chezgoga": "", "gocosmos": "02-777-0000"}                    # 스토어별 기본 번호(설정이 없을 때 들어가는 값)
    store, calls = {}, []

    def save(values, **kw):
        calls.append(dict(values))
        for k, v in values.items():
            p = naver_as.normalize(v)
            store.update({k: p}) if p else store.pop(k, None)

    def rows():
        return [{"account": a, "label": lab, "value": store.get(a) or env[a],
                 "source": "설정" if store.get(a) else ("서버 기본값" if env[a] else "없음")} for a, lab in naver_as.STORES]
    monkeypatch.setattr(naver_as, "save", save)
    monkeypatch.setattr(views, "_naver_as_rows", rows)
    monkeypatch.setattr(views, "_shared_markets", lambda: True)
    post = lambda **v: client.post("/seller/markets/naver-as", json={"values": v}).get_json()

    d = post(chezgoga="")                                                # 번호도 기본 번호도 없는 칸을 비운 채 저장
    assert d["ok"] is False and d["error"] == "번호가 비어 있어요. 번호를 넣고 저장해 주세요." and calls == []
    d = post(chezgoga="", gocosmos="")                                   # 바뀌는 게 없다 — 저장하지 않고, 저장했다고도 안 한다
    assert d["ok"] is False and d["error"] == "바뀐 것이 없어요. 비워 둔 칸에는 기본 번호가 들어가요." and calls == []
    assert [r["source"] for r in d["rows"]] == ["없음", "기본 번호"]      # 화면 낱말 — 「서버」는 안 나간다
    d = post(chezgoga="010-1111-2222", gocosmos="02-888-0000")
    assert d["ok"] and d["message"] == "A/S 전화번호를 저장했어요." and len(calls) == 1
    assert [r["source"] for r in d["rows"]] == ["설정", "설정"]
    d = post(chezgoga="", gocosmos="02-888-0000")                        # 하나는 두고 하나는 지움
    assert d["ok"] and d["message"] == "A/S 전화번호를 저장했어요. 비운 칸의 번호는 지웠어요." and "chezgoga" not in store
    d = post(chezgoga="", gocosmos="")                                   # 저장돼 있던 번호를 지움 — 기본 번호가 대신 들어간다
    assert d["ok"] and d["message"] == "A/S 전화번호를 지웠어요. 이제 기본 번호가 들어가요." and store == {}
    assert [r["source"] for r in d["rows"]] == ["없음", "기본 번호"]
    store["chezgoga"] = "010-3333-4444"
    d = post(chezgoga="")                                                # 기본 번호가 없는 스토어의 번호를 지움
    assert d["ok"] and d["message"] == "A/S 전화번호를 지웠어요." and store == {}
    n = len(calls)
    assert client.post("/seller/markets/naver-as", json={"values": {"chezgoga": "abc"}}).status_code == 400 and len(calls) == n + 1
    cat = _en("markets_connect_server.json")
    for ko in ("바뀐 것이 없어요. 비워 둔 칸에는 기본 번호가 들어가요.", "A/S 전화번호를 지웠어요.",
               "A/S 전화번호를 지웠어요. 이제 기본 번호가 들어가요.", "A/S 전화번호를 저장했어요. 비운 칸의 번호는 지웠어요."):
        assert cat.get(ko), ko
    assert _en("markets_connect.json").get("기본 번호") == "Default number"
    h = _t("markets_connect.html")
    assert "'서버 기본값': tx('기본 번호')" in h                          # 줄 옆 배지도 같은 낱말
    assert "(d && d.ok ? 'text-success' : 'text-danger')" in h           # 저장 안 된 안내는 초록이 아니다
    h = _t("markets_connect.html")
    assert "비워 두면 기본 번호가 들어가요" in h and "서버 기본값을 써요" not in h


def test_hand_market_reason_is_said_once():                            # 54
    from src.markets import registry
    assert registry._ESM_WHY == "그동안은 등록 시트를 보고 ESM PLUS에서 직접 등록해요."
    assert "아직 자동 등록을 허락하지 않았어요" in registry._ESM_STATE_LINE and "허락하지 않았어요" not in registry._ESM_WHY
    for name in ("markets.json", "markets_connect_server.json"):
        cat = _en(name)
        assert cat.get(registry._ESM_WHY) and not [k for k in cat if k.startswith("ESM Trading API 이용 승인이 아직 없어요")]
    h = _t("markets_hand.html")
    assert "운영자가" not in h and "서버에서 정하는 값" not in h
    assert "이 마켓의 판매수수료율이 아직 정해지지 않았어요." in h
    assert [k for k in _en("markets_connect.json") if k.startswith("이 마켓의 판매수수료율이 아직 정해지지 않았어요.")]


def test_market_guide_is_basic_and_speaks_plainly(client):             # 56
    from src.seller_console import advanced_gate, market_guide
    assert not advanced_gate.is_advanced_path("/seller/markets/guide")
    text = json.dumps(market_guide.get_guide(), ensure_ascii=False, default=str)
    for bad in ("not allowed(403)", "Render", "ProxyCommerce", "HTTP 500", "HTTP 406", "WAF", "500 오류"):
        assert bad not in text, bad
    html = client.get("/seller/markets/guide").get_data(as_text=True)
    assert "이 화면은 고급 기능이에요" not in html and "어댑터 연동" not in html
    tpl = _t("markets_guide.html")
    # 12-31 5차: 화면에서 글자를 바꿔 끼우지 않고 안내문 자체를 고쳤다 — 「토큰」「401」이 원문에도 화면에도 없다.
    assert "토큰과 상점 주소" not in tpl and "'401' in tip" not in tpl
    assert "연결에 실패하면 연결 정보와 상점 주소를 확인하세요." in html and "접근 토큰" not in html


def test_markets_screen_title_matches_menu_and_has_one_sync_button(client):   # 57
    h = _t("markets.html")
    assert "location.reload()\">" not in h and "markets.refresh" not in h
    html = client.get("/seller/markets").get_data(as_text=True)
    assert "마켓 상품 현황" not in html and "지금 동기화" in html
    assert re.search(r"<h1[^>]*>(?:\s|<[^>]+>)*마켓 현황", html)


def test_key_page_drops_developer_words_and_keeps_link_step():         # 58 · 67
    h = _t("personal_tokens.html")
    shown = re.sub(r"\{#.*?#\}|<!--.*?-->", "", h.split("<script>")[0], flags=re.S)
    for bad in ("API 토큰", "(해시)", "공개키", "평문", "Personal Access Token", "request.host_url", "활성 연결 키가 없습니다"):
        assert bad not in shown, bad
    assert "쓰는 연결 키가 없어요. ‘새 연결 키 발급’을 눌러 주세요." in shown
    assert "<li>{{ tx('주소 칸: 비워 두면 돼요') }}</li>" in shown and "자동으로 채워져" not in shown and "수집 이력" not in shown
    assert "지문·얼굴 정보는 <strong>이 기기에만</strong> 있고 고가브릿지로 보내지 않아요." in shown   # 12-30 사용성 2차 11: 「서버」도 뺀다
    assert "/link" in shown and "gogaBridz_bot" in shown               # 봇은 이 명령으로만 계정을 잇는다


def test_key_modal_has_one_close_after_issue_and_refreshes():          # 59
    h = _t("personal_tokens.html")
    js = h.split("<script>")[1]
    done = js.index("_genBtn.dataset.mode = 'done';")
    assert "_genPlainClose.classList.add('d-none')" in js[done:done + 200]
    reset = js.index("addEventListener('show.bs.modal'")
    assert "_genPlainClose.classList.remove('d-none')" in js[reset:reset + 600]
    hidden = js.index("addEventListener('hidden.bs.modal'")
    assert "_genBtn.dataset.mode === 'done'" in js[hidden:hidden + 160] and "location.reload()" in js[hidden:hidden + 160]
    assert ".modal-footer [data-bs-dismiss]" in js


def test_advanced_fold_promises_what_really_appears():                 # 60
    from src.seller_console import advanced_gate
    line = advanced_gate.visibility_reason(is_admin=False, plan="free", pref=False)
    assert "숨겨져 있어요" in line and "「고급 기능」" not in line and "왼쪽" not in line
    h = _t("me.html")
    assert "왼쪽 메뉴" not in h and "「고급 기능」이 나타나" not in h
    assert "켜면 메뉴에 ‘가격·정산’과 추가 기능이 더 보이고" in h and "메뉴에 항목이 더 보여요" in h


def test_me_rows_lead_where_they_say(client, monkeypatch):             # 61
    h = _t("me.html")
    assert "업그레이드" not in h and "Plus로 항상 열기" not in h and h.count("요금제 보기") == 2
    assert "_s_mail.split('@')[0]" in h and "user.email.split('@')[0]" in h
    from src.seller_console import billing_store, nav
    monkeypatch.setattr(billing_store, "get_account", lambda sid: {"plan": "free", "token_balance": 0})
    html = client.get("/seller/billing").get_data(as_text=True)
    assert "남은 충전량" not in html and 'data-role="balance-link"' not in h   # 쓰이지 않는 충전량은 보이지 않는다(2차 56)
    labels = [it["label"] for g in nav.tree("/seller/me", advanced=False) for it in g["items"]]
    assert "내 작업공간" in labels and "내 정보" not in labels


def test_notifications_screen_gives_a_next_step(client):               # 62
    h = _t("notifications.html")
    assert '새 주문 알림은 아직 연결 전이에요. <a href="/seller/orders">주문 관리</a>에서' in h
    assert "운영자에게" not in h and '<a href="/contact">문의</a>' in h
    assert "브라우저 알림 서비스가 아직 연결되지 않았어요. 준비되면 이 화면에서 켤 수 있어요." in h
    assert '<p id="pushStatus" role="status"{% if not push_key %} hidden{% endif %}>' in h
    assert client.get("/contact").status_code == 200


def test_shipping_settings_speak_plainly(client):                      # 63
    h = _t("shipping_settings.html")
    for bad in ("부피 제수", "LCL", "(cbm", "m.beyond.note", "실측 후 확정"):
        assert bad not in h, bad
    html = client.get("/seller/settings/shipping").get_data(as_text=True)
    assert "부피무게 나누는 값" in html and "사업자 해운 (큰 짐 묶음 배송)" in html and "㎥ 이상" in html
    assert "외삽" not in html and "estimated" not in html
    assert "표보다 무거우면 어림한 값이에요" in html and "표보다 부피가 크면 어림한 값이에요 · 40㎥ 이상" in html
    table = html.split('data-role="shipping-table"')[1]
    assert "해운 LCL" not in table and "cbm" not in table and table.count("표보다 부피가 크면") == 1   # 부피 표는 한 장뿐
    assert "(서버 설정)" not in h
    from src.seller_console import shipping_engine
    with pytest.raises(ValueError, match="부피무게 나누는 값은 1000~10000 사이"):
        shipping_engine.save_settings("p2b-shipping", {"provider": "percenty", "default_mode": "sea", "vol_divisor": "50"})


def test_help_menu_names_match_their_screens(client):                  # 64 · 65 · 66 · 68
    from src.seller_console import nav
    basic = {it["href"]: it["label"] for g in nav.tree("/seller/dashboard", advanced=False) for it in g["items"]}
    assert basic["/seller/guide/business"] == "사업자 등록 가이드"
    assert "/seller/bookmarklet" not in basic                           # 「북마클릿 (고급)」은 고급 기능을 켠 사람에게만
    full = {it["href"] for g in nav.tree("/seller/dashboard", advanced=True) for it in g["items"]}
    assert "/seller/bookmarklet" in full
    g = _t("guide_business.html")
    assert "API 키" not in g and "크롬 확장 설치" not in g
    assert "다음: 마켓 연결 가이드 →" in g and "고가수집기 설치</a>" in g and "마켓 연결 가이드)" in g
    c = _t("changelog.html")
    assert "CHANGELOG" not in c and "변경 이력" not in c and c.count("업데이트 소식") >= 2 and "kgp-cl-eyebrow" in c
    assert "{% block title %}고가브릿지 소개{% endblock %}" in _t("about.html")
    assert "tx('고가수집기 설치', _ctx='page title')" in _t("extension_install.html")
    assert _en("extension_install.json").get("고가수집기 설치##page title")
    assert "<title>" in client.get("/seller/changelog").get_data(as_text=True)


def test_start_guide_steps_fit_a_logged_in_seller():                   # 66 · 67
    w = _t("onboarding_wizard.html")
    cat = _en("start.json")
    for ko in ("고가수집기 설치", "설치 안내 보기", "연결 키 발급하러 가기"):
        assert f'tx("{ko}")' in w and cat.get(ko), ko
    assert "로그인 완료 · 다음" not in w and "API 토큰" not in w and '"크롬 확장 설치"' not in w
    # 12-30 사용성 2차 10: 로그인한 판매자에게는 로그인 단계를 아예 보이지 않는다(「이미 로그인되어 있어요」 빈 단계 삭제)
    assert "이미 로그인되어 있어요" not in w and "].filter(s => !(s.key === 'google' && LOGGED_IN));" in w
    assert '{{ tx("소셜 계정으로 시작") }}' in w and "고가수집기" in w


def test_bookmarklet_page_plain_words_and_phone_button():              # 66 · 68 · 69
    b = _t("bookmarklet.html")
    shown = re.sub(r"\{#.*?#\}", "", b.split("<script>")[0], flags=re.S)
    for bad in ("로더", "영속 저장", "가짜 성공", "백그라운드", "인페이지", "크롬 확장이 메인", "확장 설치하기(메인)"):
        assert bad not in shown, bad
    assert "수집 버튼이 새로 바뀌었어요." in shown and "고가수집기 설치하기 →" in shown
    assert "저장이 끝나면 그 자리에서 ‘수집 완료’가 떠요." in shown
    a = b.index('href="/seller/bookmarklet/testpage" target="_blank" rel="noopener"><i class="bi bi-patch-check">')
    row = b[b.rfind("<div", 0, a):a + 10]
    assert "flex-wrap" in row and "text-nowrap flex-shrink-0" in row


def test_diagnostics_hides_operator_words_from_sellers(monkeypatch):   # 70
    d = _t("diagnostics_home.html")
    assert "{% if is_admin %}처방 실행은 승인 뒤{% endif %}" in d
    assert d.count("{% if is_admin %}미연결 — {{") == 2 and d.count("{% else %}아직 기록이 없어요") == 2
    from src.pipeline import ops_snapshot
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_DB_URL", raising=False)
    monkeypatch.delenv("DATABASE_URL_DIRECT", raising=False)
    snap = json.dumps([ops_snapshot.registration_counts(), ops_snapshot.recent_rejections()], ensure_ascii=False, default=str)
    assert "DATABASE_URL" not in snap and "미설정" not in snap


def test_only_next_step_links_are_tall_enough_to_tap():                # 71
    assert '<a class="kgp-tap" href="/seller/collect">' in _t("markets_hand.html")
    assert '<a class="kgp-tap" href="/seller/markets/connect">' in _t("dashboard.html")
    assert re.search(r"\.kgp-tap\s*\{[^}]*min-height:\s*var\(--touch-min\)", CSS)


# ── 검수 후속(12-30): 가이드·이름·링크가 화면과 맞는지 ──────────────────────

def test_shopify_guide_steps_ask_for_the_same_values_as_the_fields(client):
    from src.seller_console import market_guide
    g = {x["key"]: x for x in market_guide.get_guide()}
    shop = g["shopify"]
    text = json.dumps([shop["flow"], shop["steps"]], ensure_ascii=False)
    for bad in ("shpss_", "shpat_", "atkn_", "API key", "토큰 발급", "아닙니다", "상점 도메인 + 토큰"):
        assert bad not in text, bad
    titles = [s["t"] for s in shop["steps"]]
    assert "Client ID와 Client Secret 복사" in titles
    assert "상점 도메인 + Client ID + Client Secret을 아래 입력칸에 붙여넣고 저장" in titles
    labels = [f["label"] for f in shop["fields"]]
    assert labels[:3] == ["상점 도메인", "Client ID", "Client Secret"]
    assert all(lab in titles[-1] for lab in labels[:3])                  # 마지막 단계가 표의 필수 칸을 그대로 부른다
    assert [f["label"] for f in g["coupang"]["fields"]][2] == "업체코드 (Vendor ID)"
    tips = json.dumps([x.get("tips") for x in market_guide.get_guide()], ensure_ascii=False)
    assert "서버 고정 IP" not in tips and "‘허용 IP’에 마켓 연결 화면에 나온 주소를 등록하세요." in tips
    html = client.get("/seller/markets/guide").get_data(as_text=True)
    if "Client ID와 Client Secret 복사" in html:                          # 가이드가 열리는 계정이면 화면에도 같은 글
        assert "shpss_" not in html and "atkn_" not in html


def test_quick_result_tip_links_to_the_collector_install_page():
    q = _t("collect_quick_result.html")
    assert '<a href="/seller/extension">고가수집기 설치 →</a>' in q
    assert '<a href="/seller/extension">Install Goga Collector →</a>' in q
    assert "/seller/markets/guide" not in q
    a, z = q.index("{% if not ok %}"), q.index("{{ tx('북마클릿 다시 보기') }}")
    assert a < z and "{% endif %}" not in q[a:z]                         # 수집에 성공한 화면엔 북마클릿 단추가 없다


def test_english_names_follow_the_renamed_screens():
    from src.seller_console import i18n, nav
    assert (i18n.t("orders.export_csv", "ko"), i18n.t("orders.export_csv", "en")) == ("주문 목록 내려받기", "Download order list")
    assert (i18n.t("markets.title", "ko"), i18n.t("markets.title", "en")) == ("마켓 현황", "Market status")
    gl = _en("glossary.json")
    assert gl["반품·환불·교환"] == "Returns, refunds & exchanges" and gl["통관고유부호 관리"] == "Customs codes"
    en = {it["href"]: it["label"] for g in nav.tree("/seller/dashboard", advanced=True, lang="en") for it in g["items"]}
    assert en["/seller/returns/inbox"] == "Returns, refunds & exchanges" and en["/seller/customs/pccc"] == "Customs codes"


def test_one_name_per_screen_in_the_leftover_places(client):
    d = _t("diagnostics_home.html")
    assert '<span class="rp-step-num">02</span>승인 반려</span>' in d and ">승인 반려 열기</a>" in d
    assert "쿠팡에 올린 상품이 반려되면 사유가 여기 쌓여요." in d
    assert "반려 감시" not in re.sub(r"\{#.*?#\}", "", d, flags=re.S) and "수집 이력" not in d
    seller_half = d[d.index("{% else %}아직 기록이 없어요"):d.index("쿠팡에 올린 상품이 반려되면")]
    assert "등록 대장" not in seller_half
    for name in ("collect_receiver.html", "collect_preview_missing.html", "personal_tokens.html"):
        assert "수집 이력" not in _t(name), name
    for name in ("bookmarklet.html", "collect_link_diag.html"):
        assert "수집 이력" not in re.sub(r"\{#.*?#\}", "", _t(name), flags=re.S), name
    cr = _en("collect_receiver.json")
    for ko in ("내 계정의 <strong>수집한 상품</strong>에서 확인·편집할 수 있어요.", "수집한 상품에서 보기"):
        assert f"tx('{ko}')" in _t("collect_receiver.html") and cr.get(ko), ko
    h = _t("collect_history.html")
    assert "치환" not in re.sub(r"//[^\n]*|\{#.*?#\}", "", h, flags=re.S)
    assert "금지어·단어 바꾸기 규칙이 없어요. 설정 화면으로 이동할게요." in h and "</i> 고가수집기 설치</a>" in h
    s = _t("sourcing.html")
    shown = s.split("<script>")[0]
    assert "URL 붙여넣기" not in s and "크롬 확장 설치" not in s and "주소 붙여넣기 · 고가수집기 · 북마클릿" in s
    assert 'href="/seller/extension">고가수집기</a>로 클릭 한 번에' in shown and "상품 페이지 주소를 입력하세요." in s
    b = _t("bookmarklet.html")
    assert b.count("고가수집기 설치하기 →</a>") == 2 and ">확장 설치하기 →" not in b
    assert "bm-v81" not in b.split("<script>")[0] and "토스트를 확인" not in b
    for name, gone in (("orders.html", ("마켓 연동에서", "마켓을 연동하면", "연동한 뒤", "마켓 연동하기")),
                       ("mobile_home.html", ("마켓을 연동하면 주문이", "마켓 연동하기")),
                       ("onboarding_wizard.html", ("마켓 연동’이란", 'tx("마켓 연동하기")')),
                       ("collect_preview.html", ("마켓 연동에서 계정 정보",)),
                       ("markets_connect.html", ("동시 연동", "연동 정보 <strong>", "따로</strong> 연동돼요"))):
        for word in gone:
            assert word not in _t(name), (name, word)
    assert _en("start.json").get("마켓 연결하기") == "Connect a market" and "마켓 연동하기" not in _en("start.json")
    mc = _en("markets_connect.json")
    assert not [k for k in mc if "동시 연동" in k or k.startswith("연동 정보 <strong>")]
    assert "상품 수집 또는 AI 상품 설명 작성으로 바로 만들 수 있어요." in _t("catalog.html")
    with patch("src.seller_console.views._check_auth", return_value=True), \
            patch("src.seller_console.word_rules.get_rules", return_value={"banned": [], "subs": []}):
        r = client.post("/seller/collect/bulk-clean", json={"item_ids": ["1"]})
    assert r.status_code == 400 and r.get_json()["no_rules"] is True
    assert r.get_json()["error"] == "금지어·단어 바꾸기 규칙이 없어요. 먼저 규칙을 저장해 주세요."


def test_ai_listing_errors_and_keyword_card_use_the_screen_names(client):
    from src.ai_listing import routes as ai_routes
    from src.seller_console import views
    with patch.object(ai_routes, "_ENABLED", False):
        for path in ("/api/ai-listing/analyze", "/api/ai-listing/generate", "/api/ai-listing/publish"):
            r = client.post(path, json={})
            assert r.status_code == 403 and r.get_json()["error"] == "지금은 AI 상품 설명 작성을 사용할 수 없어요.", path
    recs = views._build_sourcing_recommendations(keyword="텀블러", keyword_context={"rows": [{"keyword": "텀블러", "search_volume": 1200}]})
    assert recs[0]["cta_href"].startswith("/seller/keywords?q=") and recs[0]["cta_label"] == "검색어 흐름 보기"
