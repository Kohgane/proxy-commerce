"""M7(오너 2026-10-08) — 「실제 등록된 제품은 조그맣게 표시 — 중복등록·시간낭비 방지」.

- 수집 목록 각 행에 등록된 마켓만 소형 칩(쿠팡·고가네 / 쿠팡·우주대행 / 셰고가 / 고코스모스 / 11번가 / 멀티샵),
  색 = 마지막으로 알려진 상태(승인대기 회색·승인완료 초록·반려 빨강·실패 주황). 목록을 그릴 땐 마켓에 묻지 않는다.
- 과거 등록분은 기록에 번호(또는 주소)가 있으면 소급 표시.
- 등록 모달(데스크톱·폰 카드): 이미 등록된 마켓은 기본 체크 해제 + 「이미 등록됨 (ID, 날짜) — 다시 올리면 중복 상품」,
  체크하면 「중복 등록」 확인 **한 번**.
- 목록 상단 「미등록만」「등록됨만」.
"""
from __future__ import annotations

import os

import pytest

from src.seller_console import listing_status as MS

FAM = "fam-m7@example.com"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    # 오너 11-25 ④: 판매수수료율을 모르는 마켓은 「아직 준비 중」으로 잠긴다 — 운영처럼 수수료율이 정해진 상태로 잰다.
    for _mk in ("SMARTSTORE", "ELEVENST", "SHOPIFY", "WOOCOMMERCE"):
        monkeypatch.setenv(f"MARKET_COMMISSION_PCT_{_mk}", "5")
    monkeypatch.setenv("FAMILY_EMAILS", FAM)
    MS.reset_cache()
    # 목록·카드를 그릴 땐 마켓에 묻지 않는다 — 부르면 실패
    monkeypatch.setattr(MS, "query", lambda *a, **k: pytest.fail("목록 렌더가 마켓에 물었다"))
    yield


# 등록 시각은 **지금 기준**으로 만든다 — 목록 창(30·90일)은 마지막 등록 시각으로 거른다. 날짜를 글자로 박아 두면 그 창이 지나는 날
#   (10-08 + 90일 = 2027-01-06) 칩이 사라져 이 파일의 목록 테스트가 한꺼번에 죽는다(같은 꼴로 `test_m6`이 12-08에 죽었다).
#   한국 시간으로도 같은 날이 되게 UTC 03~04시를 쓴다(화면의 「MM-DD」 대조용).
from datetime import datetime as _dt, timedelta as _td, timezone as _tz
_D = (_dt.now(_tz.utc) - _td(days=2)).replace(hour=3, minute=26, second=18, microsecond=0)
AT_WOO = _D.isoformat(timespec="seconds")
AT_GOG = (_D - _td(days=1)).replace(hour=1, minute=0, second=0).isoformat(timespec="seconds")
AT_SS = _D.replace(hour=4, minute=0, second=0).isoformat(timespec="seconds")
MD = _D.strftime("%m-%d")

UPLOADED = [
    {"market": "coupang:woojoo", "market_label": "쿠팡 — 우주대행", "product_id": "16407690349", "account": "woojoo",
     "at": AT_WOO, "review": {"state": "approved", "label": "승인"}},
    {"market": "coupang:gogane", "market_label": "쿠팡 — 고가네", "product_id": "16400000001", "account": "gogane",
     "at": AT_GOG, "review": {"state": "rejected", "label": "반려"}},
    {"market": "smartstore:chezgoga", "market_label": "스마트스토어 — 셰고가", "product_id": "5551", "at": AT_SS},
    {"market": "smartstore:gocosmos", "market_label": "스마트스토어 — 고코스모스", "product_id": "5552", "at": AT_SS,
     "review": {"state": "unknown", "label": "확인 못 함"}},
    {"market": "elevenst", "market_label": "11번가", "product_id": "9001", "at": AT_SS},
    {"market": "woocommerce", "market_label": "코가네멀티샵", "external_url": "https://kohganemultishop.org/products/321",
     "at": "2026-09-01T00:00:00+00:00"},
]


def _item(seller, uploaded=None, title="플리츠 미니멀 여성 여름 세트"):
    from src.seller_console import collect_history_store as S
    ex = {"title_ko": title, "price": "168", "currency": "CNY", "images": ["https://img.alicdn.com/a.jpg"]}
    if uploaded is not None:
        ex["uploaded"] = uploaded
    return S.append(source="share", url=f"https://item.taobao.com/item.htm?id={abs(hash(title)) % 10**9}", seller_id=seller,
                    title=title, price="168", currency="CNY", extra=ex)


def _client(uid, email=None, role="seller"):
    from src.order_webhook import app
    c = app.test_client()
    with c.session_transaction() as s:
        s.update(user_id=uid, user_email=email or f"{uid}@example.com", user_role=role)
    return c


def test_chip_labels_tones_and_backfill():
    recs = MS.records({"uploaded": UPLOADED})
    assert [r["chip"] for r in recs] == ["쿠팡·고가네", "쿠팡·우주대행", "셰고가", "고코스모스", "11번가", "멀티샵"]
    assert [r["tone"] for r in recs] == ["bad", "ok", "wait", "fail", "wait", "wait"]
    assert recs[-1]["product_id"] == "321"                                   # 옛 기록 — 주소에서 번호(소급)


def test_list_rows_render_chips_without_asking_markets(monkeypatch):
    from src.seller_console import views as _V
    monkeypatch.setattr(_V, "_shared_markets", lambda: True)         # 계정 자리 이름(고가네…)은 공유 사용자 화면(오너 12-04 저녁)
    iid = _item("m7-own", UPLOADED)
    none = _item("m7-own", None, title="아직 안 올린 상품")
    h = _client("m7-own").get("/seller/collect/history?days=90").get_data(as_text=True)
    row = h.split(f'value="{iid}"')[1].split("</tr>")[0]
    # Y12-A: 뱃지 = 이름 + 마켓 표기 상태 낱말(데스크톱) · 약자(모바일) — 모양으로 상태(완료 채움·대기 테두리·반려 글자)
    for full in ("고가네 승인반려", "우주대행 승인완료", "셰고가 등록됨", "고코스모스 등록됨", "11번가 등록됨", "멀티샵 등록됨"):
        assert f'<span class="mk-full">{full}</span>' in row, full
    assert row.count('data-role="mk-chip"') == 6 and f'data-item="{iid}"' in row
    assert 'data-kind="bad"' in row and 'data-kind="done"' in row and 'data-kind="wait"' in row
    assert '<span class="mk-short">반려</span>' in row                        # 반려는 약자 대신 글자
    other = h.split(f'value="{none}"')[1].split("</tr>")[0]
    assert 'data-role="mk-chip"' not in other                                 # 등록 안 한 상품엔 칩 없음


def test_filter_registered_and_unregistered():
    iid = _item("m7-flt", UPLOADED[:1])
    none = _item("m7-flt", None, title="미등록 상품")
    c = _client("m7-flt")
    done = c.get("/seller/collect/history?reg=done&days=90").get_data(as_text=True)
    assert f'value="{iid}"' in done and f'value="{none}"' not in done
    und = c.get("/seller/collect/history?reg=none&days=90").get_data(as_text=True)
    assert f'value="{none}"' in und and f'value="{iid}"' not in und
    assert 'data-reg="none"' in und and 'class="is-on" data-reg="none"' in und


def test_phone_card_unchecks_registered_and_warns(monkeypatch):
    """가족(공유 마켓) 폰 카드: 우주대행에 이미 올렸으면 그 줄은 처음 체크 해제 + 「이미 등록됨 (번호, 날짜)」 + 칩.
    대조: 등록 기록이 없는 상품은 같은 줄이 기본(우주대행 묶음)으로 체크된다."""
    for k, v in {"COUPANG_WOOJOO_ACCESS_KEY": "a", "COUPANG_WOOJOO_SECRET_KEY": "s", "COUPANG_WOOJOO_VENDOR_ID": "A0"}.items():
        monkeypatch.setenv(k, v)
    c = _client("fam-m7", email=FAM)
    iid = _item("fam-m7", UPLOADED[:1])
    h = c.get(f"/seller/m/item/{iid}").get_data(as_text=True)
    assert 'data-role="mk-chips"' in h and ">쿠팡·우주대행</button>" in h
    box = h.split('value="coupang:woojoo"')[1].split(">")[0]
    assert "checked" not in box and 'data-registered="1"' in box
    assert f"이미 등록됨 (16407690349, {MD}) — 다시 올리면 중복 상품" in h
    fresh = _item("fam-m7", None, title="아직 안 올린 세트")
    hf = c.get(f"/seller/m/item/{fresh}").get_data(as_text=True)
    fbox = hf.split('value="coupang:woojoo"')[1].split(">")[0]
    assert "checked" in fbox and 'data-registered' not in fbox and 'data-role="mk-chips"' not in hf


def test_mark_registered_unchecks_rows():
    from src.seller_console.views import _mark_registered
    rows = [{"code": "coupang:woojoo", "checked": True}, {"code": "smartstore:gocosmos", "checked": True}]
    reg = _mark_registered(rows, {"uploaded": UPLOADED[:1]})
    assert rows[0]["checked"] is False and rows[0]["registered"]["line"] == f"이미 등록됨 (16407690349, {MD}) — 다시 올리면 중복 상품"
    assert rows[1]["checked"] is True and "registered" not in rows[1] and list(reg) == ["coupang:woojoo"]


def test_desktop_modal_unchecks_registered_tile(monkeypatch):
    # 12-30 사용성 32: 연결 안 된 마켓은 체크 칸이 없다(「연결하기」만) — 이 검사는 11번가를 연결한 판매자의 타일을 본다.
    from src.seller_console import market_credentials as _mc
    monkeypatch.setattr(_mc, "connected_markets", lambda sid, markets: {m: m == "elevenst" for m in markets})
    iid = _item("m7-desk", [UPLOADED[-2]])                                    # 11번가에 이미 등록
    h = _client("m7-desk").get(f"/seller/collect/preview/{iid}").get_data(as_text=True)
    box = h.split('id="chkElevenst"')[0].rsplit("<input", 1)[1] + h.split('id="chkElevenst"')[1].split(">")[0]
    assert "checked" not in box and 'data-registered="1"' in box
    assert f"이미 등록됨 (9001, {MD}) — 다시 올리면 중복 상품" in h


BROWSER = pytest.mark.skipif(not os.path.exists("/opt/pw-browsers/chromium") and not os.environ.get("KGP_REQUIRE_BROWSER"),
                             reason="브라우저 없음")


def _browser(page_html, path, client, act):
    pytest.importorskip("playwright.sync_api")
    from urllib.parse import urlparse
    from playwright.sync_api import sync_playwright
    exe = "/opt/pw-browsers/chromium" if os.path.exists("/opt/pw-browsers/chromium") else None
    with sync_playwright() as p:
        b = p.chromium.launch(**({"executable_path": exe} if exe else {}))
        pg = b.new_page(viewport={"width": 390, "height": 900})

        def handle(route):
            u = route.request.url
            if (urlparse(u).hostname or "") != "kgp.test":
                return route.fulfill(status=200, body=b"")
            pth = u.split("kgp.test", 1)[-1]
            if pth == path:
                return route.fulfill(status=200, content_type="text/html", body=page_html)
            r = client.open(pth, method=route.request.method)
            return route.fulfill(status=r.status_code, content_type=r.content_type or "text/plain", body=r.get_data())
        pg.route("**/*", handle)
        pg.goto("http://kgp.test" + path)
        try:
            return act(pg)
        finally:
            b.close()


@BROWSER
def test_chips_wrap_at_390px_without_overflow():
    iid = _item("m7-390", UPLOADED)
    c = _client("m7-390")
    html = c.get("/seller/collect/history?days=90").get_data(as_text=True)

    def act(pg):
        sel = f'[data-role=mk-chip][data-item="{iid}"]'
        tops = pg.eval_on_selector_all(sel, "els => els.map(e => Math.round(e.getBoundingClientRect().top))")
        box = pg.eval_on_selector(f'[data-role=mk-chips]:has({sel})', "e => [e.scrollWidth, e.clientWidth, e.getBoundingClientRect().right]")
        heights = pg.eval_on_selector_all(sel, "els => els.map(e => Math.round(e.getBoundingClientRect().height))")
        # 같은 유형: 목록 머리줄 글자(「수집 목록」·「총 n건」)가 두 줄로 쪼개지지 않는다(main 실측: 정리 후보 52px)
        head = pg.eval_on_selector_all('.ch-card-table .op-card-head > span',
                                       "els => els.map(e => Math.round(e.getBoundingClientRect().height))")
        return tops, box, heights, head
    tops, (sw, cw, right), heights, head = _browser(html, "/seller/collect/history?days=90", c, act)
    assert head and max(head) <= 26, head
    assert len(set(tops)) == 1                                                  # Y12-A: 390px에서 뱃지가 한 줄(약자)
    assert sw <= cw and right <= 390                                            # 가로 넘침 0
    assert max(heights) <= 32                                                   # 칩 글자가 세로로 쪼개지지 않는다


@BROWSER
def test_duplicate_confirm_once(monkeypatch):
    """이미 등록된 11번가 타일을 체크하면 확인 한 줄 → 「중복 등록」으로 체크 → 다시 체크할 땐 묻지 않는다."""
    # 12-30 사용성 32: 연결 안 된 마켓은 체크 칸이 없다(「연결하기」만) — 이 검사는 11번가를 연결한 판매자의 타일을 본다.
    from src.seller_console import market_credentials as _mc
    monkeypatch.setattr(_mc, "connected_markets", lambda sid, markets: {m: m == "elevenst" for m in markets})
    iid = _item("m7-dup", [UPLOADED[-2]])
    c = _client("m7-dup")
    path = f"/seller/collect/preview/{iid}"
    html = c.get(path).get_data(as_text=True)

    def act(pg):
        pg.evaluate("() => { const b = document.getElementById('chkElevenst'); b.click(); }")
        first = (pg.evaluate("() => document.getElementById('chkElevenst').checked"),
                 pg.locator('[data-role=dup-confirm]').count())
        pg.evaluate("() => document.querySelector('[data-role=dup-yes]').click()")
        after_yes = pg.evaluate("() => document.getElementById('chkElevenst').checked")
        pg.evaluate("() => { const b = document.getElementById('chkElevenst'); b.click(); b.click(); }")
        again = (pg.evaluate("() => document.getElementById('chkElevenst').checked"), pg.locator('[data-role=dup-confirm]').count())
        return first, after_yes, again
    first, after_yes, again = _browser(html, path, c, act)
    assert first == (False, 1)                                                  # 체크가 바로 안 켜지고 확인 줄
    assert after_yes is True
    assert again == (True, 0)                                                   # 한 번 확인하면 다시 묻지 않는다
