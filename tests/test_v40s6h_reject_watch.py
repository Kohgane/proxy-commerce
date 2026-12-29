"""tests/test_v40s6h_reject_watch.py — 디자인 v3 Stage 6-h: 반려 감시 뷰포트 고정.

합격 기준이 **"1920×940에 들어간다"**라서, 이 슬라이스는 문법 승계보다
"무엇을 세로로 쌓지 않을 것인가"가 본론이었다.

수리 전 실측: `scrollHeight 1760` — 뷰포트를 **820px** 넘겼다. 카드 5장 + 배너 3장이 전부 세로였다.
수리 후: 0건·실데이터·많은 행 **전부 940**(내부 스크롤 2곳으로 흡수).

로직 변경 0. 라우트·id·data-* 훅은 그대로다 — 유일한 구조 변경은 **입력칸 둘을 하나로 합친 것**이고,
그건 오너 지시(H2)다.
"""
from __future__ import annotations

import glob
import os
import re
from pathlib import Path

import pytest

TPL = Path("src/seller_console/templates/reject_watch.html")
CSS = Path("src/static/app.css")
VIEWPORT = (1920, 940)


def _body(p: Path) -> str:
    s = p.read_text(encoding="utf-8")
    s = re.sub(r"<script.*?</script>", "", s, flags=re.S)
    return re.sub(r"\{#.*?#\}|<!--.*?-->", "", s, flags=re.S)


def _js(p: Path) -> str:
    js = "\n".join(re.findall(r"<script[^>]*>(.*?)</script>", p.read_text(encoding="utf-8"), re.S))
    return re.sub(r"^\s*//.*$", "", re.sub(r"/\*.*?\*/", "", js, flags=re.S), flags=re.M)


# ── H2 구조: 입력은 하나, 분기는 버튼이 진다 ─────────────────────────────────
def test_one_input_two_buttons():
    """★ 같은 번호를 두 번 치게 하지 않는다 — 입력칸 둘을 하나로 합쳤다(오너 H2).

    합칠 수 있었던 이유: 갈리는 건 **'비웠을 때'뿐**이고 그 분기는 이미 버튼이 지고 있었다.
    조회는 비우면 감시 대상 전부, 다시 지켜보기는 전부에 걸지 않는다(상태를 되돌리는 조작이라
    대상이 명시돼야 한다). 그래서 못 합칠 이유가 없었다.
    """
    b = _body(TPL)
    assert b.count("<textarea") == 1, "입력칸이 아직 둘이다"
    assert 'id="sids"' in b and 'name="sids"' in b
    assert 'id="rearmSids"' not in b, "합치기 전 입력이 남았다"
    # 두 버튼이 같은 폼 안에서 같은 입력을 본다.
    assert 'id="rearmBtn"' in b and 'type="submit"' in b
    assert "document.getElementById('sids')" in _js(TPL)


def test_empty_input_means_different_things_and_says_so():
    """★ 비웠을 때 의미가 갈린다 — 화면이 그걸 **말한다**(가짜 일괄 실행 0)."""
    b, js = _body(TPL), _js(TPL)
    assert "비워 두면 <strong>감시 대상 전부</strong>를 조회합니다." in b
    assert "번호를 적었을 때만 실행돼요" in b
    # 코드도 같은 약속을 지킨다: 비면 전부가 아니라 **차단**이다.
    guard = js.split("if (!sids.length)")[1][:200]
    assert "전부에 대해 실행하지 않아요" in guard and "return" in guard


# ── H1 합격 기준: 한 화면 ────────────────────────────────────────────────────
def _chrome_executable():
    installed = Path(os.environ.get("PROGRAMFILES", "")) / "Google/Chrome/Application/chrome.exe"
    if installed.is_file():
        return str(installed)
    return next(iter(glob.glob("/opt/pw-browsers/chromium-*/chrome-linux*/chrome")), None)


def _pw_ok():
    try:
        import playwright.sync_api  # noqa: F401
    except Exception:
        return False
    if _chrome_executable():
        return True
    cache = Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or (Path.home() / ".cache" / "ms-playwright"))
    return cache.is_dir() and any(cache.glob("chromium-*"))


# 부트스트랩은 앱이 CDN으로 싣는 **실제 스타일시트**다. 없이 재면 다른 화면을 재는 것이고,
# 그 숫자로 "한 화면에 들어간다"를 말할 수 없다(CI 실측: 없으면 940 대신 1161).
# 그래서 **조용히 넘어가지 않고** 못 찾으면 그 사실이 실패로 드러나게 한다.
_BS_CANDIDATES = ("src/static/vendor/bootstrap-5.3.3/bootstrap.min.css",
                  "node_modules/bootstrap/dist/css/bootstrap.min.css",
                  "/tmp/bsdl/node_modules/bootstrap/dist/css/bootstrap.min.css")
BOOTSTRAP = next((p for p in _BS_CANDIDATES if Path(p).exists()), None)
CSS_FILES = tuple(x for x in (BOOTSTRAP, "src/static/app.css", "src/static/m_shell.css",
                              "src/seller_console/static/seller.css",
                              "src/seller_console/static/console.css") if x)

PROBE = """() => {
  const scrollers = [];
  document.querySelectorAll('.rw-page *').forEach(function (e) {
    const s = getComputedStyle(e);
    if (/(auto|scroll)/.test(s.overflowY) && e.scrollHeight > e.clientHeight + 4) scrollers.push(1);
  });
  // scrollHeight는 뷰포트보다 작아지지 않는다(clamp) — 그래서 '넘쳤나'만 알려주고 **여유는 못 보여준다.**
  //   여유를 재려면 콘텐츠의 실제 바닥을 봐야 한다. CI엔 우리 웹폰트가 없어 글자 높이가 미세하게
  //   다르니, 로컬에서 딱 맞춘 값은 CI에서 넘칠 수 있다(6-h에서 실제로 그렇게 깨졌다).
  const main = document.querySelector('main').getBoundingClientRect();
  // 6-h-2: '보이나'가 아니라 **스크롤이 필요한가**를 잰다 — 넘침이 0이면 스크롤바는 그려지지 않는다.
  //   (헤드리스는 오버레이 스크롤바라 거터 폭으로는 판별이 안 된다. 넘침이 정직한 신호다.)
  const need = [];
  document.querySelectorAll('.rw-page .op-card-body, .rw-page .table-responsive').forEach(function (e) {
    need.push({y: e.scrollHeight - e.clientHeight, x: e.scrollWidth - e.clientWidth});
  });
  return {total: document.documentElement.scrollHeight, vh: window.innerHeight,
          contentBottom: Math.round(main.bottom), scrollers: scrollers.length, need: need,
          cols: document.querySelectorAll('.rw-page > .rw-col').length};
}"""


def _rows(n):
    base = [
        {"sid": "16369251981", "title": "ALPAKA 에어 슬링 크로스백", "comment": "임시저장",
         "kind": "saved_pending", "kind_ko": "임시저장(승인요청 누락)", "wing_state": "saved",
         "prescription": "request_approval", "prescription_ko": "승인 재요청(PUT approvals) — 재등록 아님"},
        {"sid": "16359486080", "title": "PopSockets 그립톡 스탠드", "comment": "대표이미지 최소 500*500 미달",
         "kind": "image_spec", "kind_ko": "이미지 규격", "prescription": "reupload",
         "prescription_ko": "이미지 재수집·교체 후 재제출", "wing_state": "rejected"},
        {"sid": "16359486081", "title": "무명 파우치", "comment": "담당자 검토 결과 반려되었습니다.",
         "kind": "unknown", "kind_ko": "미분류", "prescription": "manual",
         "prescription_ko": "오너 확인 필요", "comment_is_status_only": True, "wing_state": "rejected"},
    ]
    return (base * ((n // 3) + 1))[:n]


def _render(n_scan, n_watch):
    from flask import render_template

    from src.order_webhook import app
    from src.pipeline import reject_watch as RW
    os.environ.setdefault("SELLER_CONSOLE_AUTH", "0")
    app.jinja_env.cache.clear()
    rows = _rows(n_scan)
    sc = None
    if n_scan:
        by_kind, by_state = {}, {}
        for r in rows:
            by_kind[r["kind"]] = by_kind.get(r["kind"], 0) + 1
            by_state[r["wing_state"]] = by_state.get(r["wing_state"], 0) + 1
        sc = {"alert": f"반려·임시저장 {n_scan}건", "rows": rows, "by_kind": by_kind, "scanned": n_scan,
              "needs_manual": sum(1 for r in rows if r["kind"] == "unknown"), "by_state": by_state,
              "labels": {"rejected": "반려", "saved": "임시저장"},
              "actionable": sum(1 for r in rows if r["kind"] != "unknown"),
              "info_only": sum(1 for r in rows if r["kind"] == "unknown"), "error": None}
    watch = [{"sid": f"1636925{1900 + i}", "title": "감시 대상 상품", "account": "gogane",
              "market_url": "https://www.coupang.com/vp/products/1"} for i in range(n_watch)]
    with app.test_request_context("/seller/sourcing/reject-watch"):
        html = render_template("reject_watch.html", page="sourcing", scan=sc, account="gogane",
                               sids_text="", approved=True, kinds=RW.REJECTION_KINDS,
                               watch={"connected": True, "note": "", "rows": watch})
    style = "".join(f"<style>{Path(p).read_text(encoding='utf-8')}</style>"
                    for p in CSS_FILES if Path(p).exists())
    return html.replace("</head>", style + "</head>", 1)


def _measure(n_scan, n_watch):
    from playwright.sync_api import sync_playwright
    exe = _chrome_executable()
    html = _render(n_scan, n_watch)
    with sync_playwright() as pw:
        br = pw.chromium.launch(**({"executable_path": exe} if exe else {}))
        pg = br.new_page(viewport={"width": VIEWPORT[0], "height": VIEWPORT[1]})
        pg.set_default_timeout(15000)
        pg.route("**/*", lambda r: (r.continue_() if r.request.url.startswith("file://") else r.abort()))
        pg.set_content(html, wait_until="domcontentloaded")
        pg.wait_for_timeout(400)
        r = pg.evaluate(PROBE)
        br.close()
    return r


@pytest.mark.skipif(not _pw_ok(), reason="크로미움 없음 — 정직하게 skip")
@pytest.mark.parametrize("n_scan,n_watch,label", [(0, 0, "0건"), (3, 3, "실데이터"), (18, 6, "많은 행")])
def test_fits_one_viewport(n_scan, n_watch, label):
    """★ 1920×940에서 **body 스크롤바 0**(오너 H1). 데이터가 늘어도 넘치지 않는다.

    행이 늘 때 페이지가 자라면 상한이 무는 게 아니라 '지금 데이터에서만 맞는' 레이아웃이다.
    그래서 18행짜리도 같이 잰다 — 상한이 실제로 무는지가 이 계약의 값어치다.
    """
    assert BOOTSTRAP, ("부트스트랩 CSS를 못 찾았다 — 라이브와 **다른 화면**을 재게 된다. "
                       f"찾은 자리: {_BS_CANDIDATES}")
    r = _measure(n_scan, n_watch)
    assert r["cols"] == 2, "2단이 아니다"
    assert r["total"] <= r["vh"], f"{label}: scrollHeight {r['total']} > 뷰포트 {r['vh']}"
    # 여유도 함께 못 박는다 — 0px로 맞추면 폰트가 다른 환경에서 바로 넘친다(그게 CI를 깨뜨렸다).
    assert r["contentBottom"] <= r["vh"] - 20, \
        f"{label}: 콘텐츠 바닥 {r['contentBottom']} — 여유 20px 미만이면 다른 환경에서 넘친다"


@pytest.mark.skipif(not _pw_ok(), reason="크로미움 없음 — 정직하게 skip")
def test_internal_scroll_is_exactly_two_places():
    """★ 세로 스크롤은 **감시 대상 · 분류표 안에서만**(오너 H1). 셋째가 생기면 실패한다."""
    assert _measure(18, 6)["scrollers"] == 2
    # 분류표가 없는 0건 화면에선 하나뿐이다 — 없는 스크롤을 만들지도 않는다.
    assert _measure(0, 6)["scrollers"] <= 1


def test_caps_are_measured_not_guessed():
    """상한은 실측으로 정했다 — 주석이 그 근거를 들고 있어야 다음 사람이 함부로 못 키운다."""
    css = CSS.read_text(encoding="utf-8")
    slice_ = css.split("Stage 6-h")[1]
    assert ".rw-card-watch" in slice_ and ".rw-card-table" in slice_
    assert "1760" in slice_, "수리 전 실측치가 주석에 없다"
    # 뷰포트를 dvh로 잠그지 않았다 — 상단 배너 유무로 어긋나기 때문이다(그 판단도 남긴다).
    assert "dvh" in slice_


# ── H3 배너 3장 다이어트: 자리만 바꾼다, 정보는 0 손실 ───────────────────────
BANNER_SENTENCES = [
    "반려된 쿠팡 상품의 <strong>반려 사유</strong>",          # ① 상단 설명
    "재등록·삭제 실행은 관리자 승인 뒤",
    "마켓에는 아무것도 보내지 않아요",
    "심사 결과를 다시 확인하고 싶은 상품",
    "2시간마다 자동 점검",                                                  # 감시 대상 푸터
    "쿠팡에 실제 사유를 물어보는",
    "재등록·삭제·재승인 요청은 승인 후에만 가능해요",                                       # ③ 하단 요약
    "브랜드 수정요청·증빙 필요는 자동 조치하지 않습니다",
]


@pytest.mark.parametrize("sentence", BANNER_SENTENCES)
def test_no_information_was_dropped(sentence):
    """★ 배너를 접었지 **지우지 않았다**(오너 H3: 없앤 정보 0).

    자리를 옮기는 수리에서 가장 흔한 사고가 '줄이다가 문장을 잃는 것'이다. 문장 단위로 못 박는다.
    """
    assert sentence in _body(TPL), f"배너 다이어트에서 사라진 문장: {sentence}"


def test_gate_banner_became_one_badge():
    """★ 게이트 노랑 배너 → 자물쇠 뱃지 하나. 상태는 한눈에, 사유는 뱃지가 물고 있는다."""
    b = _body(TPL)
    # 남은 `pc-status` 배너는 **조회 실패(scan.error)** 하나뿐이다 — 그건 배너가 맞다(진짜 경보).
    assert b.count("pc-status ") == 1 and "{{ scan.error }}" in b, "배너가 더 남았다"
    assert "처방 실행 <strong>보류</strong>" not in b, "게이트가 아직 배너 문장이다"
    assert "bi-lock" in b and "bi-{% if approved %}unlock{% else %}lock{% endif %}" in b
    assert "실행 승인됨" in b and "실행 보류" in b
    # 왜 잠겼는지는 title이 들고 있다(정보 0 손실).
    assert "REJECT_WATCH_APPROVED" not in b and "관리자 승인이 필요해요" in b


def test_intro_banner_is_folded_not_deleted():
    """★ 상단 설명 배너 → 1줄 + 접힘. 요약 줄은 접혀 있어도 읽힌다."""
    b = _body(TPL)
    assert '<details class="rw-note">' in b and "<summary>" in b
    assert "반려 사유와 조치 방법 안내" in b


def test_summary_banner_moved_into_the_table_foot():
    """★ 하단 요약 배너 → 분류표 카드 푸터 **한 줄**로 흡수(카드 경계 하나가 줄었다)."""
    b = _body(TPL)
    foot = b.split("rw-card-table")[1].split("op-card-foot")[1].split("</div>")[0]
    assert "{{ scan.alert }}" in foot and "조치 대상" in foot
    assert foot.count("<span") <= 2, "푸터가 다시 여러 줄이 됐다"


# ── 로직 변경 0 (훅 계약) ────────────────────────────────────────────────────
HOOKS = ('id="account"', 'id="sids"', 'id="rearmBtn"', 'id="rearmResult"', "/admin/reject-watch/rearm",
         "/admin/reject-watch/apply", "rw-apply", 'id="rwResult-', "rw-result", "rwRender(",
         "RW_ACTION_KO", "RW_TONE_ICON", "pcConfirm(", 'action="/seller/sourcing/reject-watch"')


@pytest.mark.parametrize("hook", HOOKS)
def test_hooks_survive(hook):
    assert hook in TPL.read_text(encoding="utf-8"), hook


def test_apply_button_still_gated():
    """게이트가 잠겨 있으면 실행 버튼은 비활성 + 사유 표기(비가역 방어는 디자인보다 위)."""
    b = _body(TPL)
    locked, enabled = b.split("{% elif not approved %}", 1)[1].split("{% else %}", 1)
    assert "관리자 승인 필요" in locked and "<button" not in locked
    assert "rw-apply" in enabled and "게이트 잠김" not in b


def test_code_color_is_a_token_now():
    """★ 6-g에서 SKU 하나만 잡고 지나간 유형이 여기서 또 나왔다(감시 대상 상품번호).

    화면마다 클래스를 붙이면 다음 화면에서 또 만난다 — 부트스트랩 변수를 우리 토큰으로 덮어 끝냈다.
    """
    css = CSS.read_text(encoding="utf-8")
    assert "--bs-code-color: var(--text-muted)" in css


def test_screen_renders():
    os.environ.setdefault("SELLER_CONSOLE_AUTH", "0")
    from src.order_webhook import app
    assert app.test_client().get("/seller/sourcing/reject-watch").status_code == 200


# ── 6-h-2: 스크롤바 다이어트 ─────────────────────────────────────────────────
@pytest.mark.skipif(not _pw_ok(), reason="크로미움 없음 — 정직하게 skip")
def test_no_scrollbar_when_nothing_overflows():
    """★ 행 1개면 내부 스크롤바가 **하나도 안 그려진다**(오너 6-h-2).

    수리 전엔 행이 하나여도 세로·가로 스크롤바가 같이 떴다. 원인은 데이터가 아니라
    `.op-card-body::after`(스크롤 페이드) 한 줄이었다 —
      · 오른쪽 음수 마진 24px이 그대로 `scrollWidth`에 얹혀 **가로** 스크롤바를 만들고,
      · 자기 높이 24px이 `scrollHeight`에 얹혀 **세로** 스크롤바를 만들었다.
    같은 규칙을 쓰는 네 화면(orders·catalog·markets·reject-watch)이 전부 24px로 같았다 —
    화면 문제가 아니라 **규칙 문제**라는 증거였다.
    """
    r = _measure(1, 1)
    over = [n for n in r["need"] if n["y"] > 0 or n["x"] > 0]
    assert not over, f"넘칠 게 없는데 스크롤이 생겼다: {over}"


@pytest.mark.skipif(not _pw_ok(), reason="크로미움 없음 — 정직하게 skip")
def test_horizontal_scroll_never_comes_back():
    """★ 가로 스크롤은 **어떤 행 수에서도** 0이다 — 세로는 넘치라고 만든 자리지만 가로는 아니다."""
    for n_scan, n_watch in ((1, 1), (3, 3), (18, 6)):
        r = _measure(n_scan, n_watch)
        assert all(n["x"] == 0 for n in r["need"]), f"{n_scan}행에서 가로 스크롤 부활: {r['need']}"


def test_fade_is_gone_because_it_was_erasing_text():
    """★ 이 계약은 **뒤집혔다.** 예전엔 페이드가 *어떻게 있어야 하나*를 못 박았다:

        "페이드는 장식이다 — 장식이 스크롤 크기를 늘리면 그건 장식이 아니라 결함이다."
        (음수 마진으로 자기 높이를 상쇄하는지 검사)

    크기 기여는 그렇게 0이 됐다. 그런데 6-h-2 주석에 같이 적은 "넘칠 게 없으면 여백 위에 겹쳐
    보이지 않는다"는 **틀렸고**, 그 문장이 그대로 계약이 돼 두 슬라이스를 지나갔다.

    2026-09-07 재부검 실측(픽셀 비교): `content:""`로 상시 render되고, 음수 마진이 페이드를
    마지막 자식 박스 안으로 끌어들여 마지막 줄과 14px 겹쳐 — **글자 픽셀의 91%를 지웠다.**
    이 화면(반려 감시)에서도 보존율 9%였다. 그래서 장식을 뺐다.

    상세와 대안 실측(scroll-driven은 의사요소에서 구동 안 됨)은
    `tests/test_op_card_fade_autopsy.py`. 여기선 **이 화면이 그 수리를 되돌리지 않는지**만 지킨다.
    """
    css = re.sub(r"/\*.*?\*/", "", CSS.read_text(encoding="utf-8"), flags=re.S)
    assert ".op-card-body::after" not in css, "글자를 지우던 페이드가 되살아났다"
    # 크기 기여 0이라는 옛 계약의 **의도**는 남는다 — 이제는 '스크롤바가 넘칠 때만 그려진다'로 지킨다.
    assert "scrollbar-width: thin" in css


def test_scrollbar_is_slim_tokenized_and_arrowless():
    """★ 스크롤바도 우리 것 — 얇게, 토큰색으로, 화살표 없이(오너 6-h-2)."""
    css = CSS.read_text(encoding="utf-8")
    assert "scrollbar-width: thin" in css
    assert "scrollbar-color: color-mix(in srgb, var(--ink)" in css
    thumb = css.split("::-webkit-scrollbar-thumb,")[-1].split("}")[0]
    assert "color-mix(in srgb, var(--ink)" in thumb and "#" not in thumb, "하드코딩 색"
    btn = css.split("::-webkit-scrollbar-button,")[-1].split("}")[0]
    assert "display: none" in btn, "스크롤 화살표가 남았다"
    # 트랙은 투명 — 안 쓰는 홈이 회색 띠로 남으면 없던 선이 하나 생긴 것처럼 읽힌다.
    track = css.split("::-webkit-scrollbar-track,")[-1].split("}")[0]
    assert "transparent" in track


# ── 6-h-3: 쿠팡이 한 말 · 세로 리사이즈 · WING 링크 ──────────────────────────
def test_fold_shows_coupang_words_not_json():
    """★ N1 — [자세히] 안은 **쿠팡이 한 말**이다(시각 + 상태 + 문구), JSON 전문이 아니다.

    셀러가 알고 싶은 건 응답 스키마가 아니라 무슨 일이 있었는지다. 재료는 이미 있었다 —
    이력의 `comment` 원문·`statusName`·시각. 없는 값은 **지어내지 않고** 그 자리를 비운다.
    """
    js = _js(TPL)
    assert "rw-tl-line" in js and "'(쿠팡: '" in js.replace('" (쿠팡: "', "'(쿠팡: '") or "쿠팡: " in js
    # 상태만 있고 문구가 없으면 문구를 만들어 붙이지 않는다.
    assert "t.comment ? ' (쿠팡: ' + t.comment + ')' : ''" in js
    # 시각을 못 읽으면 원문 그대로 — 형식을 지어내지 않는다.
    assert "return String(at) + ' — ';" in js
    # 서버가 재료를 싣는다(발명 0: 이력에 있는 것만).
    from src.pipeline import reject_watch as RW
    tl = RW.timeline({"data": [{"statusName": "반려", "comment": "이미지", "createdAt": "2026-09-04 10:12"},
                               {"statusName": "판매중", "createdAt": "2026-09-07 09:00"}]})
    assert [e["status"] for e in tl] == ["반려", "판매중"]
    assert tl[1]["comment"] == "" and tl[1]["at"] == "2026-09-07 09:00"


def test_raw_survives_one_layer_deeper():
    """★ 원문을 **지운 게 아니라 한 겹 더 넣었다** — 부검 가치는 그대로(6-f-3 규율 승계)."""
    js = _js(TPL)
    assert "rw-raw-inner" in js and "'원문 보기'" in js
    assert "pre.textContent = raw" in js, "원문을 innerHTML로 넣으면 실행 위험"
    css = CSS.read_text(encoding="utf-8")
    assert ".rw-raw-inner" in css


def test_json_never_reaches_the_screen():
    """★ JSON 키·중괄호·영문 필드명이 **화면 글자로** 나가지 않는다(6-f-3 셀러 언어 연장).

    타임라인은 `data-timeline` 속성으로 나른다 — 속성값은 렌더되는 글자가 아니다.
    """
    b = _body(TPL)
    assert "data-timeline=" in b                      # 나르는 건 속성
    # 화면 텍스트 자리에 JSON 표기가 없다(속성·주석 제외하고 본다).
    visible = re.sub(r'\s(data-timeline|title)="[^"]*"', " ", b)
    for token in ('{"', '"}', "statusName", "createdAt"):
        assert token not in visible, f"화면에 JSON 흔적: {token}"


def test_cards_resize_vertically_only():
    """★ N2 — 유저가 카드를 세로로 늘린다. 가로는 금지(2단 그리드가 무너진다)."""
    b, css = _body(TPL), CSS.read_text(encoding="utf-8")
    assert b.count("rw-resizable") == 2, "리사이즈 대상은 감시 대상·분류표 둘"
    rule = css.split(".rw-resizable {")[1].split("}")[0]
    assert "resize: vertical" in rule and "max-height: none" in rule
    assert "resize: both" not in css and "resize: horizontal" not in css
    # 그립이 보여야 있는 줄 안다 + 모바일에선 끈다(3px 그립은 손가락으로 못 잡는다).
    assert ".rw-resizable::before" in css
    mobile = css.split("@media (max-width: 991.98px)")[1].split("\n}")[0]
    assert "resize: none" in mobile


def test_wing_link_for_pre_approval_rows():
    """★ N3 — 심사 전 상품은 구매자 URL에 아무것도 없다. WING 상품조회로 보낸다.

    URL 형식은 **오너 스크린샷 실측**을 그대로 승계했다(`vendor-inventory/list?searchKeywords=`).
    발명 0: 이 세션에선 wing.coupang.com에 접근할 수 없어 딥링크를 스스로 확인할 방법이 없었다.
    """
    b = _body(TPL)
    assert "wing.coupang.com/vendor-inventory/list?searchKeywords={{ w.sid }}" in b
    assert "WING에서 찾기" in b and "WING 상품조회에서 이 번호로 찾습니다" in b
    # 구매자 URL은 **승인/판매중일 때만**.
    assert "{% if w.status in ('approved', 'selling') and w.market_url %}" in b
    # 상태가 화면까지 와야 가를 수 있다 — 큐가 status를 싣는다.
    reg = Path("src/db/market_registrations_pg.py").read_text(encoding="utf-8")
    assert '"status": r["status"]' in reg and "market_url, status, owner_seller_id, source_url FROM market_registrations" in reg


@pytest.mark.skipif(not _pw_ok(), reason="크로미움 없음 — 정직하게 skip")
def test_resize_does_not_break_the_initial_viewport_contract():
    """★ 늘리는 건 유저 선택이지만 **초기 렌더**는 여전히 한 화면이다(H1 유지)."""
    r = _measure(18, 6)
    assert r["total"] <= r["vh"] and r["contentBottom"] <= r["vh"] - 20
