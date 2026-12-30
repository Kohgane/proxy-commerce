"""tests/test_leftovers_1231.py — 12-31 남은 일 정리에서 고친 것이 다시 풀리지 않게."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


# ── 마켓 연결 드로어: 저장 결과가 닫기 단추를 가리지 않는다 ─────────────────────────
# 증상(1280 실측): 「저장」을 누르면 결과 알림이 화면 오른쪽 위에 떴는데, 그 자리가 드로어 닫기 단추였다.
# 고침: 드로어가 열려 있는 동안 결과는 단추 줄 바로 위에 적는다. 드로어가 닫혀 있을 때만 구석 알림이 뜬다.
_TOAST_BROWSER = pytest.mark.skipif(not os.path.exists("/opt/pw-browsers/chromium") and not os.environ.get("KGP_REQUIRE_BROWSER"),
                                    reason="브라우저 없음")
_TOAST_FORM = "[...document.querySelectorAll('#mcDrawer form')].find(f => f.offsetParent)"
_TOAST_READ = """() => {
  const box = e => { const b = e.getBoundingClientRect(); return [b.left, b.top, b.right, b.bottom]; };
  const f = %s, x = document.querySelector('#mcDrawer .dh button'), n = f.querySelector('[data-role=save-result]');
  const xb = box(x), hit = document.elementFromPoint((xb[0] + xb[2]) / 2, (xb[1] + xb[3]) / 2);
  return {text: n.innerText.trim(), cls: n.className, shown: !!n.offsetParent, note: box(n), close: xb,
          save: box(f.querySelector('[data-action=save]')), drawer: box(document.getElementById('mcDrawer')),
          toasts: document.querySelectorAll('.pc-toast').length, close_on_top: !!(hit && hit.closest('#mcDrawer .dh button')),
          test_shown: !f.querySelector('[data-role=test-result]').classList.contains('d-none'),
          over: document.documentElement.scrollWidth - innerWidth};
}""" % _TOAST_FORM


def _kst_stamp(day_time: str, year: int = 2026) -> str:
    """화면의 날짜 표기 — 올해면 「MM-DD HH:MM」, 다른 해면 앞에 연도가 붙는다(해가 바뀌어도 이 시험이 맞게)."""
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone(timedelta(hours=9)))
    return (f"{year}-" if now.year != year else "") + day_time


def _toast_client(uid):
    from src.order_webhook import app
    c = app.test_client()
    with c.session_transaction() as s:
        s.update(user_id=uid, user_email=f"{uid}@example.com", user_role="seller")
    return c


def _toast_browser(client, width, act, fake):
    """Flask 테스트 클라이언트를 브라우저 뒤에 세운다. 밖으로 나가는 요청은 빈 응답, `fake(method, path)`가 값을 주면 그 JSON."""
    pytest.importorskip("playwright.sync_api")
    from urllib.parse import urlparse
    from playwright.sync_api import sync_playwright
    from tests._pw import launch_opts
    with sync_playwright() as p:
        b = p.chromium.launch(**launch_opts())
        pg = b.new_context(viewport={"width": width, "height": 900}, reduced_motion="reduce").new_page()   # 밀려 들어오는 도중에 재지 않게
        pg.set_default_timeout(5000)

        def handle(route):
            q = route.request
            if (urlparse(q.url).hostname or "") != "kgp.test":
                return route.fulfill(status=200, body=b"")
            path = q.url.split("kgp.test", 1)[-1]
            canned = fake(q.method, path)
            if canned is not None:
                return route.fulfill(status=200, content_type="application/json", body=json.dumps(canned))
            heads = {k: v for k, v in q.headers.items() if k in ("content-type", "x-csrf-token", "x-requested-with", "accept")}
            r = client.open(path, method=q.method, data=q.post_data_buffer, headers=heads)
            return route.fulfill(status=r.status_code, content_type=r.content_type or "text/plain", body=r.get_data())
        pg.route("**/*", handle)
        try:
            return act(pg)
        finally:
            b.close()


def test_connect_drawer_has_one_result_line_above_the_buttons(monkeypatch, tmp_path):
    from src.seller_console import market_credentials as mc
    monkeypatch.setattr(mc, "_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(mc, "_pg_links", lambda: None)
    html = _toast_client("lo1231-toast-a").get("/seller/markets/connect").get_data(as_text=True)
    forms = re.findall(r'<form class="market-connect-form mc-drawer-form".*?</form>', html, re.S)
    assert len(forms) >= 5
    for form in forms:
        assert form.count('data-role="save-result"') == 1
        note = form.index('<div class="mc-say d-none" data-role="save-result" role="status"></div>')
        assert form.index('data-role="test-result"') < note < form.index('data-action="test"') < form.index('data-action="save"')
        assert form.count("btn-primary") == 1                      # 주황 단추는 여전히 「저장」 하나
    css = (ROOT / "src/static/app.css").read_text(encoding="utf-8")
    block = css[css.index("/* 드로어 안 알림"):css.index("/* 쿠팡: 연결에 꼭 필요한 칸 밖은 접어 둔다. */")]
    for cls in (".mc-say {", ".mc-say-info {", ".mc-say-success {", ".mc-say-warning {", ".mc-say-danger {"):
        assert cls in block, cls
    for banned in ("border-radius: 50%", "clip-path", "polygon(", "var(--line)", "tabular-nums", "!important", "position: fixed", "transition"):
        assert banned not in block, banned
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", block)            # 색은 토큰으로만


@_TOAST_BROWSER
@pytest.mark.parametrize("width", [1280, 390])
def test_connect_save_result_never_covers_the_drawer_close_button(monkeypatch, tmp_path, width):
    from src.seller_console import market_credentials as mc
    monkeypatch.setattr(mc, "_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(mc, "_pg_links", lambda: None)
    answers = []

    def fake(method, path):
        if method == "POST" and path.startswith("/seller/markets/connect/") and answers:
            return answers.pop(0)
        return None

    def save(pg, value):
        pg.evaluate("(v) => { const f = %s; f.querySelector('[data-role=save-result]').className = 'mc-say d-none';"
                    " f.querySelectorAll('input[name]').forEach(el => { if (el.type !== 'file') el.value = v; });"
                    " f.querySelector('[data-action=save]').click(); }" % _TOAST_FORM, value)
        pg.locator("#mcDrawer [data-role=save-result]:not(.d-none)").first.wait_for(state="visible")
        return pg.evaluate(_TOAST_READ)

    def act(pg):
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.goto("http://kgp.test/seller/markets/connect")
        pg.evaluate("() => { mcSelect('coupang'); mcOpenDrawer('coupang'); }")
        pg.wait_for_function("() => Math.abs(document.getElementById('mcDrawer').getBoundingClientRect().right - innerWidth) < 1")   # 드로어가 제자리에 온 뒤에 잰다
        empty = save(pg, "")
        answers.append({"ok": True, "status": {"connected": True, "has_seller_credentials": True, "fields": [{"has_value": True}]}})
        saved = save(pg, "test-key")
        answers.append({"ok": False, "error": "저장하지 못했어요."})
        failed = save(pg, "test-key")
        # 「연결 확인」 결과와 저장 결과는 같은 자리 — 둘이 함께 남지 않는다
        pg.evaluate("() => { const f = %s; f.querySelectorAll('input[name]').forEach(el => { el.value = ''; }); f.querySelector('[data-action=test]').click(); }" % _TOAST_FORM)
        pg.locator("#mcDrawer [data-role=test-result]:not(.d-none)").first.wait_for(state="visible")
        tested = pg.evaluate(_TOAST_READ)
        # 닫았다 다시 열면 지난 결과는 없다
        saved_again = (answers.append({"ok": True, "status": {"connected": True, "has_seller_credentials": True, "fields": [{"has_value": True}]}}), save(pg, "test-key"))[1]
        pg.evaluate("() => { mcCloseDrawer(); mcOpenDrawer('coupang'); }")
        pg.wait_for_function("() => Math.abs(document.getElementById('mcDrawer').getBoundingClientRect().right - innerWidth) < 1")
        reopened = pg.evaluate(_TOAST_READ)
        # 연결 해제: 드로어가 먼저 닫히고, 그 뒤에야 구석 알림이 뜬다(가릴 드로어 단추가 없다)
        answers.append({"ok": True, "status": {"connected": False, "has_seller_credentials": False, "fields": []}})
        pg.evaluate("() => { %s.querySelector('[data-action=disconnect]').click(); }" % _TOAST_FORM)
        pg.locator("#pcConfirmOk:enabled").wait_for(state="visible")
        pg.locator("#pcConfirmOk").click()
        pg.locator(".pc-toast").first.wait_for(state="visible")
        after = pg.evaluate("() => [document.getElementById('mcDrawer').classList.contains('open'), document.querySelector('.pc-toast').innerText.trim().split('\\n')[0]]")
        return errors, empty, saved, failed, tested, saved_again, reopened, after

    errors, empty, saved, failed, tested, saved_again, reopened, after = _toast_browser(_toast_client(f"lo1231-toast-{width}"), width, act, fake)
    assert errors == [] and answers == []
    for got, text, tone in ((empty, "필수 칸(* 표시)을 먼저 채워 주세요.", "warning"), (saved, "쿠팡 정보를 저장했어요.", "success"),
                            (failed, "저장하지 못했어요.", "danger"), (saved_again, "쿠팡 정보를 저장했어요.", "success")):
        assert got["text"] == text and got["cls"] == f"mc-say mc-say-{tone}" and got["shown"], got
        assert got["toasts"] == 0 and got["close_on_top"], got      # 구석 알림이 없다 · 닫기 단추 위에는 아무것도 없다
        assert not got["test_shown"] and got["over"] <= 0, got
        note, close, btn, drawer = got["note"], got["close"], got["save"], got["drawer"]
        assert note[1] >= close[3], got                             # 결과 줄은 닫기 단추보다 아래
        assert drawer[0] <= note[0] and note[2] <= drawer[2], got   # 드로어 안
        assert 0 <= btn[1] - note[3] <= 24 and note[1] >= 0 and btn[3] <= 900, got    # 단추 줄 바로 위 · 둘 다 화면 안
    assert tested["test_shown"] and not tested["shown"] and tested["toasts"] == 0, tested
    assert not reopened["shown"] and reopened["text"] == "" and reopened["cls"] == "mc-say d-none", reopened
    assert after[0] is False and after[1] == "쿠팡 연결을 해제했어요.", after       # 안쪽 이름(coupang)이 아니라 마켓 이름


# ── 상품 편집 「썸네일」: 손가락 화면에서는 사진을 누르면 메뉴가 뜬다 ───────────────────
# 증상(390·820 손가락 화면 실측): 사진마다 붙은 「대표로」「삭제」 단추가 20×20px이었다.
# 고침: 손가락 화면에서는 그 작은 단추를 감추고, 사진을 누르면 44px 단추 메뉴(크게 보기·대표로·삭제·닫기)가 뜬다.
#       마우스 화면은 그대로(올리면 사진 위 단추 · 누르면 크게).
_PM_PNG = ("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==")
_PM_URLS = [f"https://cdn.example-shop.com/{n}.jpg" for n in "abcde"]
_PM_READ = """() => {
  const size = e => { const b = e.getBoundingClientRect(); return [Math.round(b.width), Math.round(b.height)]; };
  const seen = e => !!(e.offsetWidth || e.offsetHeight);
  const d = document.getElementById('kgpPhotoMenu');
  return {
    touch: matchMedia('(hover: none)').matches,
    rows: [...document.querySelectorAll('#imageRows .img-url')].map(i => i.value.split('/').pop()),
    cards: [...document.querySelectorAll('#imageGallery .kgp-gimg')].map(size),
    small: [...document.querySelectorAll('#imageGallery .kgp-gimg-act button')].filter(seen).length,
    main: [...document.querySelectorAll('#imageGallery .kgp-gimg')].map(c => c.classList.contains('is-main')),
    open: !!d.open, title: d.querySelector('#kgpPmTitle').textContent, note: d.querySelector('#kgpPmNote').textContent,
    menu: d.open ? [...d.querySelectorAll('button')].filter(seen).map(b => [b.innerText.trim(), ...size(b)]) : [],
    box: d.open ? (b => [b.left, b.top, b.right, b.bottom])(d.getBoundingClientRect()) : null,
    big: getComputedStyle(document.getElementById('kgpLightbox')).display !== 'none',
    focus: (a => a ? [a.id || a.className, [...document.querySelectorAll('#imageGallery .kgp-gimg')].indexOf(a)] : null)(document.activeElement),
    empty: document.querySelectorAll('#imageGallery .kgp-gimg').length ? '' : document.getElementById('imageGallery').innerText.trim(),
    over: document.documentElement.scrollWidth - innerWidth};
}"""


def _pm_seller(monkeypatch, uid):
    from src.order_webhook import app  # noqa: F401
    from src.seller_console import collect_history_store as ch, market_credentials as mc, views
    monkeypatch.setenv("ADMIN_EMAILS", "owner@example.com")
    monkeypatch.setenv("ADMIN_USER_IDS", "owner-1")
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "1")
    monkeypatch.setattr(views, "_AUTH_ENABLED", True)
    monkeypatch.setattr(mc, "_load_all", lambda sid: {})
    got = ch.append(source="extension", url="https://www.example-shop.com/products/canvas-tote", title="캔버스 토트백 베이지",
                    image=_PM_URLS[0], price="58.00", currency="USD", seller_id=uid,
                    extra={"title_ko": "캔버스 토트백 베이지", "price": "58.00", "currency": "USD", "images": list(_PM_URLS)})
    return _toast_client(uid), (got if isinstance(got, str) else got["id"])


def _pm_browser(client, width, touch, act):
    pytest.importorskip("playwright.sync_api")
    import base64
    from urllib.parse import urlparse
    from playwright.sync_api import sync_playwright
    from tests._pw import launch_opts
    png = base64.b64decode(_PM_PNG)
    with sync_playwright() as p:
        b = p.chromium.launch(**launch_opts())
        pg = b.new_context(viewport={"width": width, "height": 900}, has_touch=touch, is_mobile=touch, reduced_motion="reduce").new_page()
        pg.set_default_timeout(5000)

        def handle(route):
            q = route.request
            host = urlparse(q.url).hostname or ""
            if host == "cdn.example-shop.com":
                return route.fulfill(status=200, content_type="image/png", body=png)
            if host != "kgp.test":
                return route.fulfill(status=200, body=b"")
            heads = {k: v for k, v in q.headers.items() if k in ("content-type", "x-csrf-token", "x-requested-with", "accept")}
            r = client.open(q.url.split("kgp.test", 1)[-1], method=q.method, data=q.post_data_buffer, headers=heads)
            return route.fulfill(status=r.status_code, content_type=r.content_type or "text/plain", body=r.get_data())
        pg.route("**/*", handle)
        try:
            return act(pg)
        finally:
            b.close()


def _pm_open_thumbs(pg, item_id):
    pg.goto(f"http://kgp.test/seller/collect/preview/{item_id}")
    pg.wait_for_function("() => document.querySelectorAll('#imageGallery .kgp-gimg').length === 5")
    pg.evaluate("() => { kgpEtab('thumb'); document.getElementById('imageGallery').scrollIntoView({block: 'center'}); }")
    pg.locator("#imageGallery .kgp-gimg").first.wait_for(state="visible")


def test_photo_menu_markup_and_css_follow_the_house_rules(monkeypatch):
    client, item_id = _pm_seller(monkeypatch, "lo1231-pm-html")
    html = client.get(f"/seller/collect/preview/{item_id}").get_data(as_text=True)
    menu = html[html.index('<dialog id="kgpPhotoMenu"'):]
    menu = menu[:menu.index("</dialog>")]
    assert re.findall(r'data-pm="(\w+)"', menu) == ["view", "main", "del", "close"]
    for label in ("크게 보기", "대표로", "삭제", "닫기"):
        assert f"</i> {label}</button>" in menu or f">{label}</button>" in menu, label
    assert "btn-primary" not in menu and "style=" not in menu       # 주황 단추를 늘리지 않는다 · 인라인 스타일 없음
    assert "사진을 누르면 크게 보기·대표로·삭제를 고를 수 있어요" in html and "삭제·대표 지정은 사진 위 단추" not in html
    css = (ROOT / "src/static/app.css").read_text(encoding="utf-8")
    block = css[css.index("/* 사진 메뉴 — 손가락으로 쓰는 화면에서"):]
    block = block[:block.index("\n}\n", block.index("@media (max-width: 575.98px)")) + 3]
    for cls in re.findall(r'class="([^"]+)"', menu):
        for name in cls.split():
            if name.startswith("kgp-pm"):
                assert re.search(r"\." + re.escape(name) + r"(?![\w-])", block), name
    assert ".kgp-pm .btn { min-height: var(--touch-min); }" in block
    assert "@media (hover: none) {\n  .kgp-gimg { cursor: pointer; }\n  .kgp-gimg .kgp-gimg-act { display: none; }\n}" in block
    for banned in ("border-radius: 50%", "clip-path", "polygon(", "var(--line)", "tabular-nums", "!important", "position: fixed", "transition"):
        assert banned not in block, banned
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", block)            # 색은 토큰으로만


@_TOAST_BROWSER
@pytest.mark.parametrize("width", [390, 820])
def test_photo_menu_on_touch_screens_gives_44px_actions_that_really_act(monkeypatch, width):
    client, item_id = _pm_seller(monkeypatch, f"lo1231-pm-{width}")

    def act(pg):
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        _pm_open_thumbs(pg, item_id)
        card = lambda n: pg.locator("#imageGallery .kgp-gimg").nth(n)
        pick = lambda what: pg.locator(f"#kgpPhotoMenu [data-pm={what}]").tap()
        out = {"start": pg.evaluate(_PM_READ)}
        card(2).tap()
        pg.locator("#kgpPhotoMenu[open]").wait_for(state="visible")
        out["menu"] = pg.evaluate(_PM_READ)
        pick("close")
        out["closed"] = pg.evaluate(_PM_READ)
        card(2).tap(); pick("view")
        out["viewed"] = pg.evaluate(_PM_READ)
        pg.locator("#kgpLbClose").tap()
        card(2).tap(); pick("main")
        out["promoted"] = pg.evaluate(_PM_READ)
        card(0).tap()
        pg.locator("#kgpPhotoMenu[open]").wait_for(state="visible")
        out["main_menu"] = pg.evaluate(_PM_READ)
        pg.mouse.click(5, 5)                                         # 메뉴 바깥(어두운 곳)
        out["dismissed"] = pg.evaluate(_PM_READ)
        ask = lambda yes: (pg.locator("#pcConfirmOk:enabled").wait_for(state="visible"), out.setdefault("asked", pg.evaluate("() => [document.getElementById('pcConfirmBody').innerText.trim(), document.getElementById('pcConfirmOk').innerText.trim(), document.getElementById('pcConfirmCancel').innerText.trim()]")),
                           pg.locator("#pcConfirmOk" if yes else "#pcConfirmCancel").tap(), pg.locator("#pcConfirmModal").wait_for(state="hidden"))
        card(4).tap(); pick("del"); ask(False)                  # 「삭제」는 한 번 묻는다 — 그대로 두면 아무것도 지워지지 않는다
        out["kept"] = pg.evaluate(_PM_READ)
        card(4).tap(); pick("del"); ask(True)
        out["deleted"] = pg.evaluate(_PM_READ)
        for _ in range(4):                                         # 남은 사진을 모두 지운다
            card(0).tap(); pick("del"); ask(True)
        out["none"] = pg.evaluate(_PM_READ)
        return errors, out

    errors, out = _pm_browser(client, width, True, act)
    assert errors == []
    start, menu = out["start"], out["menu"]
    assert start["touch"] and start["rows"] == ["a.jpg", "b.jpg", "c.jpg", "d.jpg", "e.jpg"]
    assert start["small"] == 0 and not start["open"]                # 사진 위 20px 단추는 없다
    assert all(w >= 44 and h >= 44 for w, h in start["cards"]), start
    assert menu["open"] and not menu["big"] and menu["title"] == "3번째 사진" and menu["note"] == "전체 5장 가운데 3번째예요."
    assert [b[0] for b in menu["menu"]] == ["크게 보기", "대표로", "삭제", "닫기"]
    assert all(w >= 44 and h >= 44 for _, w, h in menu["menu"]), menu
    left, top, right, bottom = menu["box"]
    assert left >= 0 and right <= width and top >= 0 and bottom <= 900 and menu["over"] <= 0, menu
    assert not out["closed"]["open"] and out["closed"]["rows"] == start["rows"]          # 「닫기」는 아무것도 바꾸지 않는다
    assert out["viewed"]["big"] and not out["viewed"]["open"] and out["viewed"]["rows"] == start["rows"]
    assert out["promoted"]["rows"] == ["c.jpg", "a.jpg", "b.jpg", "d.jpg", "e.jpg"]      # 「대표로」 = 맨 앞으로
    assert out["promoted"]["main"] == [True, False, False, False, False] and not out["promoted"]["open"]
    assert out["main_menu"]["title"] == "대표 사진" and out["main_menu"]["note"] == "지금 대표 사진이에요."
    assert [b[0] for b in out["main_menu"]["menu"]] == ["크게 보기", "삭제", "닫기"]       # 이미 대표인 사진에는 「대표로」가 없다
    assert not out["dismissed"]["open"] and out["dismissed"]["rows"] == out["promoted"]["rows"]
    assert out["promoted"]["focus"] == ["kgp-gimg is-main", 0]                         # 새로 그린 대표 사진 칸에 자리가 남는다
    assert out["asked"] == ["5번째 사진을 지울까요?", "삭제", "그대로 두기"]
    assert out["kept"]["rows"] == out["promoted"]["rows"] and out["kept"]["focus"] == ["kgp-gimg", 4]
    assert out["deleted"]["rows"] == ["c.jpg", "a.jpg", "b.jpg", "d.jpg"] and len(out["deleted"]["cards"]) == 4
    assert out["deleted"]["focus"] == ["kgp-gimg", 3]                                  # 지운 자리 옆 사진
    # 셀러가 다 지운 것은 「화면이 못 읽은 것」이 아니다 — 빨간 고장 문장이 아니라 지웠다는 말이 나온다
    assert out["none"]["rows"] == [] and out["none"]["empty"] == "사진을 모두 지웠어요. ‘이미지 추가’로 다시 넣을 수 있어요."
    assert out["none"]["focus"] == ["addImgUrl", -1] and out["none"]["over"] <= 0
    assert out["deleted"]["over"] <= 0


@_TOAST_BROWSER
def test_photo_gallery_with_a_mouse_is_unchanged(monkeypatch):
    client, item_id = _pm_seller(monkeypatch, "lo1231-pm-mouse")

    def act(pg):
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        _pm_open_thumbs(pg, item_id)
        start = pg.evaluate(_PM_READ)
        pg.locator("#imageGallery .kgp-gimg").nth(2).hover()
        hovered = pg.evaluate(_PM_READ)
        pg.locator("#imageGallery .kgp-gimg").nth(2).locator(".kgp-gimg-star").click()
        starred = pg.evaluate(_PM_READ)
        pg.locator("#imageGallery .kgp-gimg").nth(4).hover()
        pg.locator("#imageGallery .kgp-gimg").nth(4).locator(".kgp-gimg-del").click()
        deleted = pg.evaluate(_PM_READ)
        pg.locator("#imageGallery .kgp-gimg img").nth(1).click()
        clicked = pg.evaluate(_PM_READ)
        return errors, start, hovered, starred, deleted, clicked

    errors, start, hovered, starred, deleted, clicked = _pm_browser(client, 1280, False, act)
    assert errors == []
    assert not start["touch"] and start["small"] == 0 and hovered["small"] == 2          # 올리면 사진 위 단추 둘
    assert starred["rows"] == ["c.jpg", "a.jpg", "b.jpg", "d.jpg", "e.jpg"]
    assert deleted["rows"] == ["c.jpg", "a.jpg", "b.jpg", "d.jpg"]
    assert clicked["big"] and not clicked["open"]                    # 누르면 메뉴가 아니라 크게 보기


# ── 마켓 이름: 한국어 화면에서는 「쇼피파이」 하나, 영어 화면에서는 Shopify ─────────────────
# 증상: 장부 · 정산과 마켓 연결 · 마켓 현황 · 상품 편집의 마켓 고르기에 영어 이름 Shopify가 그대로 나왔다(다른 화면은 쇼피파이).
# 고침: 이름표(마켓 등록부 → 연결 화면 · 등록 결과 · 뱃지 · 주문 · 정산)를 「쇼피파이」로 맞추고, 영어 이름은 사전(market_names)이 낸다.
_SHOP_KO, _SHOP_EN = "쇼피파이", "Shopify"
_SHOP_SCREENS = ("/seller/markets", "/seller/markets/connect", "/seller/markets/connect/shopify", "/seller/markets/guide",
                 "/seller/pricing", "/seller/orders", "/seller/dashboard")


def _shop_visible(html):
    """화면에 보이는 글자와 읽어 주는 속성만 — 스크립트 · 스타일 · 주석 · 주소(myshopify.com)는 뺀다."""
    body = re.sub(r"(?is)<(script|style)\b.*?</\1>|<!--.*?-->", " ", html)
    said = " ".join(re.findall(r'(?:title|aria-label|placeholder|alt)="([^"]*)"', body))
    return re.sub(r"(?i)\S*myshopify\.com\S*", " ", re.sub(r"<[^>]+>", " ", body) + " " + said)


def _shop_app(monkeypatch):
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "0")
    from src.order_webhook import app
    monkeypatch.setitem(app.config, "TESTING", True)
    return app


def _shop_get(app, lang, path):
    c = app.test_client()
    c.set_cookie("kgp_lang", lang)
    r = c.get(path)
    assert r.status_code == 200, (path, r.status_code)
    return r.get_data(as_text=True)


def test_shopify_has_one_korean_name_in_every_label_table():
    from src.markets import registry
    from src.markets.adapters.base import get_marketplace_meta
    from src.seller_console import home_bundles, listing_status, market_credentials, market_guide, upload_dispatcher
    assert registry.get("shopify").label == _SHOP_KO and registry.labels()["shopify"] == _SHOP_KO
    assert registry.get("shopify").public_name == _SHOP_EN            # 공개 소개 페이지는 예전 표기 그대로
    assert market_credentials.MARKET_LABELS["shopify"] == _SHOP_KO
    assert upload_dispatcher.MARKET_LABELS["shopify"] == _SHOP_KO and upload_dispatcher.MARKET_LABELS.get("shopify") == _SHOP_KO
    assert listing_status.BADGE_NAMES["shopify"] == _SHOP_KO and listing_status.chip_label("shopify") == _SHOP_KO
    assert get_marketplace_meta("shopify")["label"] == _SHOP_KO
    assert dict(home_bundles.MY_MARKETS)["shopify"] == _SHOP_KO
    guide = next(g for g in market_guide.MARKET_GUIDE if g["key"] == "shopify")
    assert guide["label"] == _SHOP_KO and guide["official_label"] == "쇼피파이 관리자 열기"
    from src.media import video_silent
    line = video_silent.MARKET_VIDEO["shopify"][1]                # 영상이 있는 상품의 등록 화면에 그대로 찍히는 줄
    assert line.startswith(_SHOP_KO + ":") and _SHOP_EN not in line
    assert _SHOP_EN not in " ".join(video_silent.market_lines(("coupang", "smartstore", "elevenst", "shopify")))


def test_shopify_english_name_lives_in_the_market_name_catalog():
    from src.seller_console import i18n
    assert i18n.lookup(_SHOP_KO, ("market_names",)) == _SHOP_EN
    assert i18n.lookup("쇼피파이 관리자 열기", ("markets_connect_server",)) == "Open Shopify Admin"
    assert i18n.lookup("쇼피파이 업로드 성공 (ID: {id})", ("manual_collect",)) == "Uploaded to Shopify (ID: {id})"
    assert "쇼피파이 업로드 성공 (ID: {id})" in i18n.MESSAGE_FRAMES
    for name in i18n.catalog_names():
        stale = [k for k in i18n.catalog(name) if _SHOP_EN in k and re.search(r"[가-힣]", k)]
        assert not stale, (name, stale)                                # 한국어 원문 열쇠에 영어 이름이 남으면 그 문장은 영어로 안 옮겨진다


def test_settlement_names_shopify_in_korean_and_keeps_english_in_english_mode(monkeypatch):
    from tests import _i18n_seeds as seeds
    app = _shop_app(monkeypatch)
    seeds.SEEDS["seller_console.settlement_report"](app, monkeypatch)
    cells = {lang: re.findall(r'class="st-mk">([^<]*)<', _shop_get(app, lang, "/seller/settlement?month=2026-12")) for lang in ("ko", "en")}
    assert _SHOP_KO in cells["ko"] and _SHOP_EN not in cells["ko"] and "쿠팡" in cells["ko"] and "11번가" in cells["ko"]
    assert _SHOP_EN in cells["en"] and _SHOP_KO not in cells["en"] and "Coupang" in cells["en"]
    assert not [c for c in cells["ko"] if re.fullmatch(r"[a-z0-9_:]+", c.strip())]   # 마켓 칸에 코드가 그대로 나오지 않는다


@pytest.mark.parametrize("path", _SHOP_SCREENS)
def test_korean_seller_screens_do_not_say_shopify_in_english(monkeypatch, path):
    seen = _shop_visible(_shop_get(_shop_app(monkeypatch), "ko", path))
    assert _SHOP_EN not in seen, re.findall(r".{0,30}Shopify.{0,30}", seen)[:3]
    for code in ("elevenst", "smartstore", "11st"):                    # 마켓 코드가 글자로 보이지 않는다
        assert not re.search(r"(?<![\w./@-])%s(?![\w./-])" % code, seen), (path, code)


def test_korean_connect_and_market_screens_show_the_korean_name(monkeypatch):
    app = _shop_app(monkeypatch)
    for path in ("/seller/markets", "/seller/markets/connect", "/seller/markets/connect/shopify", "/seller/markets/guide"):
        assert _SHOP_KO in _shop_visible(_shop_get(app, "ko", path)), path
    assert "쇼피파이 연결" in _shop_visible(_shop_get(app, "ko", "/seller/markets/connect/shopify"))


@pytest.mark.parametrize("path", ("/seller/markets", "/seller/markets/connect", "/seller/markets/connect/shopify"))
def test_english_mode_keeps_the_english_market_name(monkeypatch, path):
    seen = _shop_visible(_shop_get(_shop_app(monkeypatch), "en", path))
    assert _SHOP_EN in seen and _SHOP_KO not in seen, re.findall(r".{0,30}쇼피파이.{0,30}", seen)[:3]


def test_shopify_connection_message_uses_the_korean_name(monkeypatch):
    for k in [k for k in os.environ if k.startswith("SHOPIFY_")]:
        monkeypatch.delenv(k, raising=False)
    from src.markets.adapters.shopify import ShopifyAdapter
    res = ShopifyAdapter().check_connection()
    assert res["ok"] is False and res["message"] == "쇼피파이 연결 설정이 누락되었습니다."


# ── 소싱처 가격·품절 변동: 768~1199px에서도 옆으로 밀지 않는다 ─────────────────────────
# 증상(820·1024 실측): 메뉴 옆 칸이 504·644px인데 표가 765px로 서서 「변화」와 「변화 확인」이 칸 밖에 있었다.
# 고침: 이 폭에서는 줄 묶음(.table-cards-lg)으로 선다 — 값마다 이름표를 달고, 표에 있던 값은 하나도 빼지 않는다. 폰 카드와 1200px부터의 표는 그대로다.
_MON_MID = "(min-width: 768px) and (max-width: 1199.98px)"
_MON_TITLE = "캔버스 토트백 베이지 대형 사이즈 여행용 숄더백 방수 원단 지퍼 포켓 어깨끈 길이 조절"
_MON_STATUS = "확인 불가 (봇 차단/네트워크/비표준 페이지)"
_MON_LABELS = ("소싱처", "수집가", "마지막 확인", "변화")
_MON_READ = """() => {
  const t = document.querySelector('main table'), w = t.closest('.table-responsive'), box = w.getBoundingClientRect();
  const rows = [...t.tBodies[0].rows], vis = e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
  const edge = e => { const r = e.getBoundingClientRect(); return [Math.round(r.left - box.left), Math.round(r.right - box.right), Math.round(r.height)]; };
  const parts = rows.flatMap(r => [...r.querySelectorAll('td, td a, td button, td .pc-badge')]).filter(vis);
  return {sw: w.scrollWidth, cw: w.clientWidth, over: document.documentElement.scrollWidth - innerWidth,
          row: getComputedStyle(rows[0]).display, head: vis(t.tHead),
          left: Math.min(...parts.map(e => edge(e)[0])), right: Math.max(...parts.map(e => edge(e)[1])),
          clipped: rows.flatMap(r => [...r.cells]).filter(c => c.scrollWidth > c.clientWidth + 1).map(c => c.dataset.label || c.className),
          labels: rows.map(r => [...r.querySelectorAll('td[data-label]')].map(c => [c.dataset.label, getComputedStyle(c, '::before').content, vis(c)])),
          text: rows.map(r => r.innerText.replace(/\\s+/g, ' ').trim()),
          checks: rows.map(r => edge(r.querySelector('.mon-check-btn'))), links: rows.map(r => edge(r.querySelector('.mon-src a'))),
          titles: rows.map(r => edge(r.querySelector('.mon-title'))), badges: [...t.querySelectorAll('.mon-change .pc-badge')].map(edge),
          stops: [...t.querySelectorAll('.mon-stop-btn')].filter(vis).map(b => [b.innerText.trim()].concat(edge(b))),
          rowH: rows.map(r => Math.round(r.getBoundingClientRect().height))};
}"""


@pytest.fixture
def mon_seller(monkeypatch, request):
    """소싱처 변화 화면에 줄 넷을 가진 판매자: 확인 불가(긴 글) · 품절(판매중지 단추 둘) · 가격 변동 · 변화 없음. 끝나면 지운다."""
    from src.order_webhook import app  # noqa: F401
    from src.seller_console import collect_history_store as ch, market_credentials as mc, views
    monkeypatch.setenv("ADMIN_EMAILS", "owner@example.com")
    monkeypatch.setenv("ADMIN_USER_IDS", "owner-1")
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "1")
    monkeypatch.setattr(views, "_AUTH_ENABLED", True)
    monkeypatch.setattr(mc, "_load_all", lambda sid: {})
    uid = "lo1231-mon-" + re.sub(r"\W+", "-", request.node.name)
    at = "2026-12-29T10:00:00"
    seeds = (({"summary": _MON_STATUS, "change": "unknown", "checked_at": at}, None),
             ({"summary": "품절", "change": "out_of_stock", "checked_at": at},
              [{"market": "coupang:gogane", "product_id": "123456789"},
               {"market": "smartstore:woojoo", "channel_product_no": "9876543210", "product_id": "55"}]),
             ({"summary": "가격 58.00 → 64.00 USD (+10.3%)", "change": "price", "checked_at": at}, None),
             ({"summary": "", "change": "none", "checked_at": at}, None))
    ids = []
    for n, (mon, uploaded) in enumerate(seeds):
        extra = {"monitor": mon}
        if uploaded:
            extra["uploaded"] = uploaded
        got = ch.append(source="extension", url=f"https://www.example-shop-with-a-long-name.com/products/tote-{n}", title=_MON_TITLE,
                        image="", price="58.00", currency="USD", seller_id=uid, extra=extra)
        ids.append(got if isinstance(got, str) else got["id"])
    yield _toast_client(uid)
    ch.delete(ids, seller_id=uid)


def _mon_open(client, width, touch=False, tap=False):
    """화면을 열어 잰다. `tap`이면 첫 줄의 「변화 확인」을 눌러 그 줄이 고쳐지는지도 본다(소싱처로 나가는 요청은 지어낸 답)."""
    pytest.importorskip("playwright.sync_api")
    from urllib.parse import urlparse
    from playwright.sync_api import sync_playwright
    from tests._pw import launch_opts
    asked = []
    with sync_playwright() as p:
        b = p.chromium.launch(**launch_opts())
        pg = b.new_context(viewport={"width": width, "height": 900}, has_touch=touch, reduced_motion="reduce").new_page()
        pg.set_default_timeout(5000)
        pg.add_init_script("try { localStorage.setItem('kgp_monitor_auto', '0'); } catch (e) {}")   # 열자마자 도는 자동 확인이 재는 도중 줄을 바꾸지 않게

        def handle(route):
            q = route.request
            if (urlparse(q.url).hostname or "") != "kgp.test":
                return route.fulfill(status=200, body=b"")
            path = q.url.split("kgp.test", 1)[-1]
            if q.method == "POST" and path.startswith("/seller/sourcing/monitor/check"):
                asked.append(json.loads(q.post_data or "{}"))
                return route.fulfill(status=200, content_type="application/json", body=json.dumps(
                    {"results": [{"change": "none", "summary": "변화 없음", "checked_kst": "2026-12-31 09:00 KST"}]}))
            heads = {k: v for k, v in q.headers.items() if k in ("content-type", "x-csrf-token", "x-requested-with", "accept")}
            r = client.open(path, method=q.method, data=q.post_data_buffer, headers=heads)
            return route.fulfill(status=r.status_code, content_type=r.content_type or "text/plain", body=r.get_data())
        pg.route("**/*", handle)
        try:
            pg.goto("http://kgp.test/seller/sourcing/monitor")
            got = pg.evaluate(_MON_READ)
            if tap:
                row = pg.locator("main table tbody tr").first
                row.locator(".mon-check-btn").click()
                pg.wait_for_function("() => document.querySelector('main table tbody tr .mon-checked').textContent.includes('12-31')")
                got["after"] = pg.evaluate("() => document.querySelector('main table tbody tr').innerText.replace(/\\s+/g, ' ').trim()")
            got["asked"] = asked
            return got
        finally:
            b.close()


def _mon_media(css, query):
    out = []
    for m in re.finditer(r"@media\s*" + re.escape(query) + r"\s*\{", css):
        depth, i = 1, m.end()
        while depth and i < len(css):
            depth += {"{": 1, "}": -1}.get(css[i], 0)
            i += 1
        out.append(css[m.end():i - 1])
    return "\n".join(out)


def test_monitor_table_is_marked_for_row_groups_and_css_follows_the_house_rules():
    html = (ROOT / "src/seller_console/templates/sourcing_monitor.html").read_text(encoding="utf-8")
    css = (ROOT / "src/static/app.css").read_text(encoding="utf-8")
    assert html.count('<table class="table table-hover align-middle mb-0 table-cards table-cards-lg mon-table">') == 1
    assert "pc-swiss-table" not in html                                # PC 표의 한 줄 말줄임은 끌어오지 않는다(값이 잘린다)
    for label in _MON_LABELS:                                          # 머리줄을 접으면 이름표가 값의 이름이다
        assert html.count(f'data-label="{label}"') == 1, label
    assert html.count('class="small text-nowrap mon-price" data-label="수집가"') == 1
    for cls in ("mon-table", "mon-price", "mon-src", "mon-checked", "mon-change", "mon-actions"):   # 템플릿의 이름마다 규칙이 있다
        assert re.search(r"\." + cls + r"\b[^{}]*\{", css), cls
    mark = "/* ④ 소싱처 변화(768~1199px)"
    assert css.count(mark) == 1
    block = css.split(mark, 1)[1]
    block = block[:block.index("\n}") + 2]
    assert f"@media {_MON_MID} {{" in block
    for banned in ("border-radius: 50%", "clip-path", "polygon(", "var(--line)", "tabular-nums", "!important", "position: fixed", "transition"):
        assert banned not in block, banned
    mid = _mon_media(css, _MON_MID)
    for part in ("table.mon-table.table-cards-lg > tbody > tr { display: flex; flex-wrap: wrap;",
                 "table.mon-table.table-cards-lg > tbody > tr > td[data-label]::before { content: attr(data-label);",
                 "table.mon-table.table-cards-lg > tbody > tr > td:is(.mon-price, .mon-checked) { flex: 0 0 auto; }"):
        assert part in mid, part
    assert "mon-table" not in _mon_media(css, "(max-width: 767.98px)")  # 폰 카드 규칙은 건드리지 않았다
    assert "display" not in "".join(re.findall(r"\.mon-stop\s*\{[^}]*\}", mid))   # 숨김(hidden)을 덮어 품절이 아닌 줄에 판매중지가 뜨지 않게


@_TOAST_BROWSER
@pytest.mark.parametrize("width,touch", [(768, True), (820, True), (1024, False), (1199, False)])
def test_monitor_fits_between_768_and_1199_and_loses_nothing(mon_seller, width, touch):
    got = _mon_open(mon_seller, width, touch=touch, tap=True)
    assert got["sw"] <= got["cw"] and got["over"] <= 0, got            # 전에는 820px에서 765/504, 1024px에서 765/644
    assert got["left"] >= -1 and got["right"] <= 1 and not got["clipped"], got
    assert got["row"] == "flex" and not got["head"], got
    assert got["labels"] == [[[k, f'"{k}"', True] for k in _MON_LABELS]] * 4, got   # 접힌 머리줄 대신 값마다 이름표
    for text in got["text"]:                                           # 표에 있던 값이 줄마다 다 있다
        for part in (_MON_TITLE, "www.example-shop-with-a-long-name.com", "58.00 USD", _kst_stamp("12-29 19:00"), "변화 확인"):
            assert part in text, (part, text)
    joined = " | ".join(got["text"])
    for part in ("쇼핑몰이 자동 확인을 막았거나 연결이 끊겼어요. 잠시 뒤 다시 확인해 주세요.", "품절", "가격 58.00 → 64.00 USD (+10.3%)", "변화 없음"):
        assert part in joined, part
    assert sorted(s[0] for s in got["stops"]) == ["스마트스토어 우주대행 · 9876543210 판매중지", "쿠팡 고가네 · 123456789 판매중지"], got
    assert all(left >= 0 and right <= 0 for _, left, right, _ in got["stops"]), got       # 품절 줄의 판매중지 단추도 칸 안
    assert sum("판매중지" in t for t in got["text"]) == 1, got["text"]                     # 품절이 아닌 줄에는 뜨지 않는다
    assert all(h <= 80 for _, _, h in got["badges"]) and all(h <= 60 for _, _, h in got["titles"]), got   # 한 글자씩 세로로 서지 않는다
    assert max(got["rowH"]) <= 460, got                                # 한 상품이 화면 반 장을 넘기지 않는다(로컬 실측 205~340px)
    if touch:
        for key in ("checks", "links", "titles"):
            assert all(h >= 44 for _, _, h in got[key]), (key, got[key])
        assert all(h >= 44 for _, _, _, h in got["stops"]), got
    assert len(got["asked"]) == 1 and "item_id" in got["asked"][0], got["asked"]            # 줄 묶음에서도 단추가 제 줄을 고친다
    assert "변화 없음" in got["after"] and "2026-12-31 09:00" in got["after"], got["after"]


@_TOAST_BROWSER
@pytest.mark.parametrize("width", [1200, 1280])
def test_monitor_is_still_a_plain_table_from_1200(mon_seller, width):
    got = _mon_open(mon_seller, width)
    assert got["row"] == "table-row" and got["head"], got
    assert got["sw"] <= got["cw"] and got["over"] <= 0 and got["right"] <= 1, got
    assert all(c in ("none", "normal") for row in got["labels"] for _, c, _ in row), got   # 표에는 이름표가 붙지 않는다


@_TOAST_BROWSER
def test_monitor_phone_cards_are_unchanged(mon_seller):
    got = _mon_open(mon_seller, 390, touch=True)
    assert got["row"] == "flex" and not got["head"] and got["sw"] <= got["cw"] and got["over"] <= 0, got
    assert got["labels"] == [[[k, f'"{k}"', True] for k in _MON_LABELS]] * 4, got
    assert all(h >= 44 for _, _, h in got["checks"]), got


# ── 영어 모드: 내 작업공간 · 요금제와 거기서 가는 화면(계정 삭제 · 연결 키 · 알림 설정) ──────────
# 증상(1280 · 390 실측): 영어 모드로 열어도 /seller/me · /seller/billing 과 그 아래 화면이 한국어 그대로였다.
# 고침: 여섯 화면을 영어 화면으로 등록하고 사전(my_page · billing · account_delete · personal_tokens · notifications)을 붙였다.
_ME_EN_SCREENS = {"seller_console.my_page": "내 작업공간", "seller_console.billing_page": "요금제",
                  "seller_console.account_delete_page": "계정 삭제", "seller_console.personal_tokens": "연결 키",
                  "seller_console.notifications": "알림", "seller_console.me_notifications": "알림"}
_ME_EN_CATALOGS = ("my_page", "billing", "account_delete", "personal_tokens", "notifications")


def _me_en_app(monkeypatch):
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "0")
    from src.order_webhook import app
    monkeypatch.setitem(app.config, "TESTING", True)
    return app


def _me_en_client(app, lang, session=None):
    c = app.test_client()
    c.set_cookie("kgp_lang", lang)
    with c.session_transaction() as s:
        s.update(session or {"user_id": "u-me-en", "user_email": "me-en@example.com", "user_role": "seller"})
    return c


def _me_en_shown(html):
    """화면에 보이는 글자와 읽어 주는 속성 — 스크립트 · 스타일 · 주석은 뺀다."""
    body = re.sub(r"(?is)<(script|style)\b.*?</\1>|<!--.*?-->", " ", html)
    said = " ".join(re.findall(r'(?:title|aria-label|placeholder|alt)="([^"]*)"', body))
    return re.sub(r"<[^>]+>", " ", body) + " " + said


def test_me_and_billing_screens_are_registered_as_english_with_their_own_catalogs():
    from src.seller_console import i18n, i18n_screens
    for endpoint in _ME_EN_SCREENS:
        assert i18n_screens.status(endpoint) == "en", endpoint
        assert i18n_screens.entry(endpoint).get("catalogs"), endpoint
    for name in _ME_EN_CATALOGS:
        cat = i18n.catalog(name)
        assert len(cat) >= 30, name
        assert name in i18n.SERVER_ONLY_CATALOGS, name          # 관리자 낱말이 섞여 있어 공개 사전에 싣지 않는다


@pytest.mark.parametrize("endpoint", sorted(_ME_EN_SCREENS))
def test_me_and_billing_screens_render_english_and_keep_korean(monkeypatch, endpoint):
    from tests import _i18n_seeds as seeds
    app = _me_en_app(monkeypatch)
    plan = seeds.SEEDS[endpoint](app, monkeypatch)
    en = _me_en_client(app, "en", plan.get("session")).get(plan["path"])
    assert en.status_code == 200
    html = en.get_data(as_text=True)
    assert re.search(r'<html[^>]*\blang="en"', html), endpoint
    main = re.search(r"(?is)<main\b.*?</main>", html)             # 콘솔 틀(언어 고르기의 「한국어」 · 사업자 표기)은 재지 않는다
    left = re.findall(r"[가-힣]+", _me_en_shown(main.group(0) if main else html).replace(seeds.SENTINEL, " "))
    assert not left, (endpoint, left[:12])
    ko = _me_en_client(app, "ko", plan.get("session")).get(plan["path"])
    assert ko.status_code == 200
    html = ko.get_data(as_text=True)
    assert re.search(r'<html[^>]*\blang="ko"', html) and _ME_EN_SCREENS[endpoint] in _me_en_shown(html), endpoint
    assert "/seller/i18n/en.js" not in html, endpoint          # 한국어 화면은 영어 사전을 받지 않는다


def test_billing_keeps_the_payment_method_value_and_translates_the_callback_lines(monkeypatch):
    from tests import _i18n_seeds as seeds
    app = _me_en_app(monkeypatch)
    plan = seeds.SEEDS["seller_console.billing_page"](app, monkeypatch)
    en = _me_en_client(app, "en").get(plan["path"]).get_data(as_text=True)
    # 결제사에 넘기는 값은 영어 화면에서도 한국어 그대로다(화면에 보이는 글자가 아니다).
    assert 'data-pay-method="카드"' in en and "PAY_BOX.dataset.payMethod" in en
    shown = _me_en_shown(en)
    assert "Payment for the Plus plan is complete." in shown and "(reason: PAY_PROCESS_CANCELED)" in shown
    ko = _me_en_shown(_me_en_client(app, "ko").get(plan["path"]).get_data(as_text=True))
    assert "Plus 요금제 결제가 완료되었습니다." in ko and "(사유: PAY_PROCESS_CANCELED)" in ko
    # 고르기 JSON의 사유는 부른 화면의 말을 따른다.
    body = {"plan": "no-such-plan"}
    said_en = _me_en_client(app, "en").post("/seller/billing/select", json=body, headers={"Referer": "/seller/billing"}).get_json()
    said_ko = _me_en_client(app, "ko").post("/seller/billing/select", json=body, headers={"Referer": "/seller/billing"}).get_json()
    assert said_en["ok"] is False and not re.search(r"[가-힣]", said_en["error"])
    assert said_ko["ok"] is False and re.search(r"[가-힣]", said_ko["error"])


def test_account_delete_takes_the_english_word_in_english_and_the_korean_word_in_korean(monkeypatch):
    from src.services import account_delete as AD
    app = _me_en_app(monkeypatch)
    asked = []
    monkeypatch.setattr(AD, "pending_for", lambda uid: None)
    monkeypatch.setattr(AD, "request", lambda uid, email, reason="": asked.append(uid) or {"id": "rq1", "delete_after": "2027-01-30T00:00:00+00:00"})
    ref = {"Referer": "/seller/me/delete"}
    en, ko = _me_en_client(app, "en"), _me_en_client(app, "ko")
    page = _me_en_shown(en.get("/seller/me/delete").get_data(as_text=True))
    assert AD.CONFIRM_WORD_EN == "DELETE" and "DELETE" in page and AD.CONFIRM_WORD not in page
    assert AD.CONFIRM_WORD in _me_en_shown(ko.get("/seller/me/delete").get_data(as_text=True))
    r = en.post("/seller/me/delete", json={"confirm": "nope"}, headers=ref)
    assert r.status_code == 400 and r.get_json()["error"] == "Type DELETE in the confirmation box." and not asked
    r = ko.post("/seller/me/delete", json={"confirm": "nope"}, headers=ref)
    assert r.status_code == 400 and r.get_json()["error"] == f"확인 칸에 「{AD.CONFIRM_WORD}」를 적어 주세요." and not asked
    assert en.post("/seller/me/delete", json={"confirm": "delete"}, headers=ref).get_json()["ok"] is True
    assert ko.post("/seller/me/delete", json={"confirm": AD.CONFIRM_WORD}, headers=ref).get_json()["ok"] is True
    assert len(asked) == 2


def test_passkey_answers_follow_the_connection_key_screen_language(monkeypatch):
    from src.auth import passkey_store
    app = _me_en_app(monkeypatch)
    monkeypatch.setattr(passkey_store, "delete_credential", lambda *a, **k: False)
    ref = {"Referer": "/seller/me/tokens"}
    en = _me_en_client(app, "en").post("/auth/passkey/delete", json={"credential_id": "c9"}, headers=ref).get_json()
    ko = _me_en_client(app, "ko").post("/auth/passkey/delete", json={"credential_id": "c9"}, headers=ref).get_json()
    assert en["ok"] is False and en["error"] and not re.search(r"[가-힣]", en["error"])
    assert ko["ok"] is False and re.search(r"[가-힣]", ko["error"])
    # 영어 쿠키만 있고 영어 화면에서 부른 것이 아니면(다른 주소 · 주소 없음) 한국어 그대로다.
    lone = _me_en_client(app, "en").post("/auth/passkey/delete", json={"credential_id": "c9"}).get_json()
    assert re.search(r"[가-힣]", lone["error"])
    # 목록: 기본 이름(「이 기기」)만 옮긴다 — 셀러가 지은 이름은 사전에 있는 말이어도 그대로다.
    monkeypatch.setattr(passkey_store, "list_for_user", lambda *a, **k: [{"credential_id": f"c{n}", "label": name} for n, name in enumerate(("이 기기", "삭제됨", "연결 키", "회사 노트북", ""))])
    names = lambda lang: [p["label"] for p in _me_en_client(app, lang).get("/auth/passkey/list", headers=ref).get_json()["passkeys"]]
    assert names("en") == ["This device", "삭제됨", "연결 키", "회사 노트북", ""]
    assert names("ko") == ["이 기기", "삭제됨", "연결 키", "회사 노트북", ""]


def test_me_templates_keep_the_house_rules_after_the_split():
    tpl = ROOT / "src" / "seller_console" / "templates"
    for name in ("me.html", "billing.html", "me_delete.html", "personal_tokens.html", "notifications.html"):
        text = (tpl / name).read_text(encoding="utf-8")
        script = "".join(re.findall(r"(?is)<script\b[^>]*>(.*?)</script>", text))
        bare = [m for m in re.findall(r"[가-힣][^\n]*", re.sub(r"\{\{.*?\}\}|\{#.*?#\}|\{%.*?%\}|//[^\n]*|/\*.*?\*/", " ", script, flags=re.S))]
        assert not bare, (name, bare[:5])                         # 스크립트 속 한국어는 모두 tx()를 거친다
