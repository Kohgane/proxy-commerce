"""tests/test_round3_states_errors_1231.py — 12-31 사용성 3차(상태·오류) 15~28.

실패했는데 성공이라고 하거나(15·16·25), 눌러도 아무 말이 없거나(17·18), 저장 결과가 화면 밖에 있거나(19·27),
개발자 말이 그대로 뜨던 자리(20~24·28), 터무니없는 숫자를 받던 자리(26)를 잠근다.

동작은 Flask 시험 클라이언트로, 문구·배치는 템플릿·CSS·화면 스크립트로, 화면에서만 보이는 것은 브라우저로 본다
(파이썬 소스는 글자로 읽지 않는다). 브라우저 시험은 밖으로 나가는 요청을 전부 빈 응답으로 막는다.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TPL = ROOT / "src" / "seller_console" / "templates"
LOCALE = ROOT / "src" / "seller_console" / "locale" / "en"
CSS = (ROOT / "src" / "static" / "app.css").read_text(encoding="utf-8")
ORDERS_JS = (ROOT / "src" / "seller_console" / "static" / "orders.js").read_text(encoding="utf-8")
SELLER_JS = (ROOT / "src" / "seller_console" / "static" / "seller.js").read_text(encoding="utf-8")
SELLER = "r3e-seller"
BROWSER = pytest.mark.skipif(not os.path.exists("/opt/pw-browsers/chromium") and not os.environ.get("KGP_REQUIRE_BROWSER"),
                             reason="브라우저 없음")
_OVER = "() => document.documentElement.scrollWidth - innerWidth"
CALM = "잠시 문제가 생겼어요. 잠시 후 다시 눌러 주세요."
OFFLINE = "인터넷 연결을 확인하고 다시 눌러 주세요."
LOGIN = "로그인이 풀렸어요. 다시 로그인해 주세요."
DEV_WORDS = ("Failed to fetch", "Unexpected token", "DOCTYPE", "not valid JSON", "undefined", "nginx", "RuntimeError", "502", "HTTP")


def _t(name: str) -> str:
    return (TPL / name).read_text(encoding="utf-8")


def _en(name: str) -> dict:
    return json.loads((LOCALE / name).read_text(encoding="utf-8"))


def _client(user_id, email, role="seller"):
    from tests.test_z7_orders_scope import _client as make
    return make(user_id, email, role)


@pytest.fixture()
def env(monkeypatch):
    from src.order_webhook import app  # noqa: F401
    from src.seller_console import market_credentials as mc, views
    monkeypatch.setenv("ADMIN_EMAILS", "owner@example.com")
    monkeypatch.setenv("ADMIN_USER_IDS", "owner-1")
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "1")
    for k in ("COUPANG_ACCESS_KEY", "COUPANG_SECRET_KEY", "COUPANG_VENDOR_ID", "ELEVENST_API_KEY", "OPENAI_API_KEY", "DEEPL_API_KEY",
              "NAVER_COMMERCE_CLIENT_ID", "NAVER_COMMERCE_CLIENT_SECRET"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(views, "_AUTH_ENABLED", True)
    monkeypatch.setattr(mc, "_load_all", lambda sid: {})


@pytest.fixture()
def seller(env):
    """일반 판매자(로그인 게이트 ON)."""
    return _client(SELLER, "r3e@example.com")


@pytest.fixture()
def admin(env):
    return _client("owner-1", "owner@example.com", "admin")


@pytest.fixture()
def orders_mem(monkeypatch):
    from src.seller_console.orders import sheets_adapter as oa
    monkeypatch.setattr(oa, "_pg_orders", lambda: None)
    oa._MEM.rows[:] = []
    yield oa._MEM
    oa._MEM.rows[:] = []


def _order(order_id, status="paid", marketplace="coupang"):
    from tests.test_z7_orders_scope import _row
    row = _row(order_id, SELLER, status, marketplace)
    row["placed_at"] = row["paid_at"] = "2026-12-15T03:00:00"
    row["items_json"] = json.dumps([{"sku": "S1", "title": "캔버스 토트백 베이지", "qty": 1, "unit_price_krw": "39000", "options": {}}],
                                   ensure_ascii=False)
    return row


def _item(title="Heavy Canvas Tote Bag Beige Large", desc="Thick cotton canvas tote."):
    from src.seller_console import collect_history_store as ch
    got = ch.append(source="extension", url="https://www.example-shop.com/products/canvas-tote", title=title,
                    image="https://cdn.example-shop.com/a.jpg", price="58.00", currency="USD", seller_id=SELLER,
                    extra={"title": title, "description": desc, "price": "58.00", "currency": "USD",
                           "images": ["https://cdn.example-shop.com/a.jpg"]})
    return got if isinstance(got, str) else got["id"]


def _extra(item_id):
    from src.seller_console import collect_history_store as ch
    return json.loads(ch.get(item_id, seller_ids=[SELLER]).get("extra_json") or "{}")


def _browser(client, width, act, fake=None):
    """Flask 시험 클라이언트를 브라우저 뒤에 세운다. 밖으로 나가는 요청은 빈 응답.
    `fake(method, path)`가 `"abort"`면 연결을 끊고, `(status, content_type, body)`면 그 답을, None이면 진짜 서버가 답한다.
    `KGP_SHOT_DIR`가 있으면 `pg.kgp_shot(이름)`이 화면을 그 폴더에 남긴다."""
    pytest.importorskip("playwright.sync_api")
    from urllib.parse import urlparse
    from playwright.sync_api import sync_playwright
    from tests._pw import launch_opts
    sent = []
    with sync_playwright() as p:
        b = p.chromium.launch(**launch_opts())
        pg = b.new_context(viewport={"width": width, "height": 900}).new_page()
        pg.set_default_timeout(8000)
        errors = []
        pg.on("pageerror", lambda e: errors.append(str(e)[:200]))

        def handle(route):
            q = route.request
            if (urlparse(q.url).hostname or "") != "kgp.test":
                return route.fulfill(status=200, body=b"")
            path = q.url.split("kgp.test", 1)[-1]
            if q.method != "GET":
                sent.append((q.method, path, q.post_data or ""))
            canned = fake(q.method, path) if fake else None
            if canned == "abort":
                return route.abort()
            if canned is not None:
                return route.fulfill(status=canned[0], content_type=canned[1], body=canned[2])
            heads = {k: v for k, v in q.headers.items() if k in ("content-type", "x-csrf-token", "x-requested-with", "accept")}
            r = client.open(path, method=q.method, data=q.post_data_buffer, headers=heads)
            return route.fulfill(status=r.status_code, content_type=r.content_type or "text/plain", body=r.get_data())
        pg.route("**/*", handle)

        def shot(name):
            out = os.environ.get("KGP_SHOT_DIR")
            if out:
                os.makedirs(out, exist_ok=True)
                pg.screenshot(path=os.path.join(out, f"{width}-{name}.png"), full_page=False)
        pg.kgp_shot, pg.kgp_sent, pg.kgp_errors = shot, sent, errors
        try:
            return act(pg)
        finally:
            b.close()


BAD_GATEWAY = (502, "text/html", "<!DOCTYPE html><html><head><title>502 Bad Gateway</title></head><body><h1>502 Bad Gateway</h1>nginx/1.24</body></html>")
LOGIN_PAGE = (200, "text/html", "<!doctype html><html><body><form>login</form></body></html>")


def _toasts(pg):
    return pg.eval_on_selector_all(".pc-toast .pc-toast-msg", "els => els.map(e => e.textContent.trim())")


def _clean(text):
    for word in DEV_WORDS:
        assert word not in text, f"개발자 말 「{word}」: {text}"


# ── 15: 번역이 안 됐는데 「한국어로 번역했습니다」 ────────────────────────────────────────────

class _Translator:
    """번역기 대역 — `answer(title, desc)`가 `translate_product`의 답을 만든다."""
    answer = None

    def _select_provider(self):
        return "openai"

    def translate_product(self, source, **_kw):
        return type(self).answer(source.get("title") or "", source.get("description") or "")

    def translate_options(self, options):
        return {"options": options, "translated": False}


@pytest.fixture()
def translator(monkeypatch):
    from src.seller_console import translation_usage
    from src.seller_console.ai import translator as tr
    spent = []
    monkeypatch.setattr(tr, "AITranslator", _Translator)
    monkeypatch.setattr(translation_usage, "increment", lambda sid, n: spent.append(n) or n)
    monkeypatch.setattr(translation_usage, "get_used", lambda sid: 0)
    monkeypatch.delenv("TRANSLATION_UNLIMITED", raising=False)
    return spent


def test_15_unreachable_translator_is_not_counted_as_translated(seller, translator):
    why = "MyMemory: 번역 서버에 연결하지 못했어요(네트워크·프록시 확인)"
    _Translator.answer = staticmethod(lambda t, d: {"title_ko": t, "description_ko": d, "provider": "mymemory-fallback", "error": why})
    item_id = _item()
    for _ in range(2):                                            # 두 번 눌러도 무료 횟수는 그대로
        d = seller.post("/seller/collect/bulk-translate", json={"item_ids": [item_id]}).get_json()
        assert d["ok"] and d["translated"] == 0 and d["free_used"] == 0
        assert d["results"][0]["translated"] is False and d["results"][0]["reason"] == why
        assert d["notice"] == "번역하지 못했어요. 잠시 후 다시 눌러 주세요." and d["admin_detail"] is False
    assert translator == [], "번역하지 못했는데 무료 횟수를 깎았다"
    extra = _extra(item_id)
    assert extra["translated"] is False and extra["translate_error"] == why
    html = seller.get(f"/seller/collect/preview/{item_id}").get_data(as_text=True)
    assert 'data-role="translate-failed"' in html and 'data-role="translate-done"' not in html
    assert "MyMemory" not in html.split('data-role="translate-failed"')[1][:400]


def test_15_already_korean_is_said_as_such_and_real_translation_still_counts(seller, translator):
    _Translator.answer = staticmethod(lambda t, d: {"title_ko": t, "description_ko": d, "provider": "openai"})
    same = _item("캔버스 토트백 베이지", "두꺼운 면 캔버스로 만든 토트백입니다.")
    d = seller.post("/seller/collect/bulk-translate", json={"item_ids": [same]}).get_json()
    assert d["translated"] == 0 and d["notice"] == "이미 한국어예요." and d["already_korean"] == 1 and translator == []
    assert "translate_error" not in _extra(same)
    _Translator.answer = staticmethod(lambda t, d: {"title_ko": "두꺼운 캔버스 토트백", "description_ko": "두꺼운 면 캔버스 토트백입니다.", "provider": "openai"})
    real = _item()
    d = seller.post("/seller/collect/bulk-translate", json={"item_ids": [real]}).get_json()
    assert d["translated"] == 1 and d["notice"] == "" and translator == [1]
    assert _extra(real)["translated"] is True and d["results"][0]["title_ok"] is True


def test_15_echoed_foreign_title_is_not_called_korean(seller, translator):
    # 번역기가 영어 제목을 그대로 돌려줬다 — 글이 같다고 「이미 한국어」가 아니다.
    _Translator.answer = staticmethod(lambda t, d: {"title_ko": t, "description_ko": d, "provider": "openai"})
    from src.seller_console import collect_history_store as ch
    made = ch.append(source="extension", url="https://www.example-shop.com/products/echo", title="Heavy Canvas Tote Bag Beige", image="",
                     price="58.00", currency="USD", seller_id=SELLER,
                     extra={"title": "Heavy Canvas Tote Bag Beige", "description": "Thick cotton canvas tote.", "translate_error": "old"})
    made = made if isinstance(made, str) else made["id"]
    d = seller.post("/seller/collect/bulk-translate", json={"item_ids": [made]}).get_json()
    assert d["translated"] == 0 and d["already_korean"] == 0 and d["results"][0]["unchanged"] is False
    assert d["notice"] == "번역하지 못했어요. 잠시 후 다시 눌러 주세요." and translator == []
    assert _extra(made).get("translate_error") == "old", "번역하지 못했는데 옛 실패 표시를 지웠다"


def test_15_used_up_free_quota_says_so_instead_of_try_again(seller, translator, monkeypatch):
    from src.seller_console import translation_usage
    monkeypatch.setattr(translation_usage, "get_used", lambda sid: translation_usage.free_limit())
    _Translator.answer = staticmethod(lambda t, d: {"title_ko": "번역됨", "description_ko": "번역됨", "provider": "openai"})
    item_id = _item()
    d = seller.post("/seller/collect/bulk-translate", json={"item_ids": [item_id]}).get_json()
    limit = translation_usage.free_limit()
    assert d["ok"] and d["translated"] == 0 and d["blocked"] == 1 and translator == []
    assert d["notice"] == f"무료 번역 {limit}회를 모두 썼어요. 1개는 번역하지 못했어요 — 구독하거나 충전하면 계속 번역할 수 있어요."
    assert "잠시 후" not in d["notice"] and "운영자" not in d["notice"]
    drawer, listing = _t("collect_preview.html"), _t("collect_history.html")
    branch = drawer[drawer.index("async function translateToKo()"):drawer.index("// 영문 상품명 칸")]
    assert branch.index("} else if (out.blocked > 0) {") < branch.index("const plain = out.notice ||")
    assert "pcToast(data.notice || data.message ||" in listing


def test_15_translator_crash_is_a_plain_failure_and_admin_gets_the_reason(seller, admin, translator):
    def boom(_t, _d):
        raise RuntimeError("connection refused")
    _Translator.answer = staticmethod(boom)
    item_id = _item()
    r = seller.post("/seller/collect/bulk-translate", json={"item_ids": [item_id]})
    d = r.get_json()
    assert r.status_code == 200 and d["translated"] == 0 and d["notice"] == "번역하지 못했어요. 잠시 후 다시 눌러 주세요."
    assert translator == []
    assert admin.post("/seller/collect/bulk-translate", json={"item_ids": ["no-such"]}).get_json()["admin_detail"] is True


def test_15_translate_toasts_keep_setting_names_for_the_admin_only():
    preview, history = _t("collect_preview.html"), _t("collect_history.html")
    fn = preview[preview.index("async function translateToKo()"):]
    fn = fn[:fn.index("\n}\n")]
    assert "OPENAI_API_KEY" not in fn and "DEEPL_API_KEY" not in fn and "관리자에게 키 설정" not in fn
    assert "out.notice || '번역하지 못했어요. 잠시 후 다시 눌러 주세요.'" in fn and "out.admin_detail ?" in fn
    bulk = history[history.index("async function runBulkTranslate()"):]
    bulk = bulk[:bulk.index("\n}\n")]
    assert "번역 실패 — ${topReason}" not in bulk and "번역기가 설정되지 않아" not in bulk
    assert "data.notice || '번역하지 못했어요. 잠시 후 다시 눌러 주세요.'" in bulk and "data.admin_detail ?" in bulk


# ── 16: 금지어 규칙 — 못 썼는데 「저장했습니다」 ──────────────────────────────────────────────

def test_16_word_rules_failed_write_is_a_failure_not_a_memory_save(seller, monkeypatch):
    from src.seller_console import word_rules

    def down():
        raise RuntimeError("sheet quota exceeded")
    monkeypatch.setattr(word_rules, "_SHEET_ID", "sheet-1")
    monkeypatch.setattr(word_rules, "_get_worksheet", down)
    monkeypatch.setattr(word_rules, "_in_memory", {})
    r = seller.post("/seller/listing/word-rules/save", json={"banned": "최저가", "subs": []})
    assert r.status_code == 500
    assert r.get_json() == {"ok": False, "error": "규칙을 저장하지 못했어요. 잠시 후 다시 눌러 주세요."}
    assert word_rules._in_memory == {}, "저장소가 있는데 메모리에만 두고 넘어갔다"


def test_16_word_rules_still_save_when_no_store_is_configured(seller, monkeypatch):
    from src.seller_console import word_rules
    monkeypatch.setattr(word_rules, "_SHEET_ID", "")
    monkeypatch.setattr(word_rules, "_in_memory", {})
    r = seller.post("/seller/listing/word-rules/save", json={"banned": "최저가", "subs": [{"from": "무료배송", "to": ""}]})
    assert r.status_code == 200 and r.get_json()["rules"]["banned"] == ["최저가"]


# ── 17·18: 가격 규칙·경쟁사 — 끊기면 아무 말 없음 · 두 번 누르면 둘 ─────────────────────────────

def test_17_rule_buttons_lock_and_never_print_undefined():
    tpl = _t("pricing_rules.html")
    assert 'onclick="submitCreate(this)">규칙 만들기</button>' in tpl and 'onclick="submitEdit(this)">저장</button>' in tpl
    for name in ("submitCreate", "submitEdit"):
        fn = tpl[tpl.index(f"async function {name}(btn)"):]
        fn = fn[:fn.index("\n}\n")]
        assert "if (btn && btn.disabled) return;" in fn and "setButtonLoading(btn, true, '저장 중…')" in fn
        assert "} catch (err) {" in fn and "if (!done) setButtonLoading(btn, false);" in fn
        assert "+ d.error," not in fn and "(d.error || '다시 눌러 주세요.')" in fn
    assert "const RULE_SAVE_FAIL = '규칙을 저장하지 못했어요. 연결을 확인하고 다시 눌러 주세요.';" in tpl


@BROWSER
@pytest.mark.parametrize("answer", ["abort", BAD_GATEWAY])
def test_17_rule_create_failure_is_said_once_and_sent_once(seller, answer):
    def act(pg):
        pg.goto("https://kgp.test/seller/pricing/rules")
        pg.wait_for_function("typeof submitCreate === 'function' && typeof bootstrap !== 'undefined'")
        pg.evaluate("bootstrap.Modal.getOrCreateInstance(document.getElementById('modalCreate')).show()")
        pg.wait_for_selector("#modalCreate.show")
        pg.fill("#createName", "같은이름")
        pg.evaluate("() => { const b = document.querySelector('#modalCreate .modal-footer .btn-primary'); b.click(); b.click(); }")
        pg.wait_for_selector(".pc-toast")
        pg.wait_for_function("!document.querySelector('#modalCreate .modal-footer .btn-primary').disabled")
        pg.kgp_shot("17-rule-fail")
        posts = [s for s in pg.kgp_sent if s[1] == "/seller/pricing/rules"]
        return _toasts(pg), len(posts), pg.evaluate(_OVER), pg.kgp_errors
    toasts, posts, over, errors = _browser(seller, 390, act, lambda m, p: answer if (m == "POST" and p == "/seller/pricing/rules") else None)
    assert toasts == ["규칙을 저장하지 못했어요. 연결을 확인하고 다시 눌러 주세요."], toasts
    assert posts == 1, "두 번 눌러 두 번 보냈다"
    assert over <= 1 and errors == []


def test_18_competitor_buttons_lock_and_say_a_sentence():
    tpl = _t("pricing_competitors.html")
    assert 'id="compSaveBtn" onclick="createTarget(this)">저장</button>' in tpl and "removeTarget({{ t.competitor_id | tojson }}, this)" in tpl
    create = tpl[tpl.index("async function createTarget(btn)"):tpl.index("async function removeTarget(id, btn)")]
    remove = tpl[tpl.index("async function removeTarget(id, btn)"):tpl.index("async function monitorNow")]
    assert "if (btn && btn.disabled) return;" in create and "setButtonLoading(btn, true, '저장 중…')" in create
    assert create.count("'저장하지 못했어요. 연결을 확인하고 다시 눌러 주세요.'") == 2 and "} catch (err) {" in create
    assert remove.count("'삭제하지 못했어요. 다시 눌러 주세요.'") == 2 and "} catch (err) {" in remove
    assert "'저장 실패'" not in tpl and "'삭제 실패'" not in tpl


def test_18_same_competitor_address_is_refused_the_second_time(seller):
    body = {"url": "https://www.coupang.com/vp/products/777001", "name": "텀블러"}
    first = seller.post("/seller/pricing/competitors", json=body)
    assert first.status_code == 201, first.get_json()
    try:
        again = seller.post("/seller/pricing/competitors", json=dict(body, url=body["url"] + "/"))
        assert again.status_code == 400 and again.get_json() == {"ok": False, "error": "이미 추가한 주소예요."}
        other = seller.post("/seller/pricing/competitors", json=dict(body, url="https://www.coupang.com/vp/products/777002"))
        assert other.status_code == 201
        seller.post(f"/seller/pricing/competitors/{other.get_json()['target']['competitor_id']}/delete")
    finally:
        seller.post(f"/seller/pricing/competitors/{first.get_json()['target']['competitor_id']}/delete")


@BROWSER
def test_18_competitor_save_failure_is_said_once_and_sent_once(seller):
    def act(pg):
        pg.goto("https://kgp.test/seller/pricing/competitors")
        pg.wait_for_function("typeof createTarget === 'function' && typeof bootstrap !== 'undefined'")
        pg.evaluate("bootstrap.Modal.getOrCreateInstance(document.getElementById('createModal')).show()")
        pg.wait_for_selector("#createModal.show")
        pg.fill("#compUrl", "https://www.coupang.com/vp/products/1")
        pg.evaluate("() => { const b = document.getElementById('compSaveBtn'); b.click(); b.click(); }")
        pg.wait_for_selector(".pc-toast")
        pg.wait_for_function("!document.getElementById('compSaveBtn').disabled")
        pg.kgp_shot("18-competitor-fail")
        return _toasts(pg), len([s for s in pg.kgp_sent if s[1] == "/seller/pricing/competitors"]), pg.kgp_errors
    toasts, posts, errors = _browser(seller, 390, act, lambda m, p: "abort" if m == "POST" else None)
    assert toasts == ["저장하지 못했어요. 연결을 확인하고 다시 눌러 주세요."] and posts == 1 and errors == []


# ── 19·27: 설정 저장 — 결과가 화면 밖 · 저장소가 죽으면 500 화면 ─────────────────────────────

SHIP_OK = {"provider": "percenty", "default_mode": "air", "vol_divisor": "", "lcl_threshold_cbm": "0.5"}


def _before_form(html, role):
    at = html.index(f'data-role="{role}"')
    assert at < html.index('<form method="post" class="vstack'), "결과 줄이 폼 아래에 있다"
    return html[html.rindex("<p", 0, at):html.index("</p>", at)]


def test_19_shipping_result_sits_above_the_form_and_rejection_keeps_what_was_typed(seller):
    ok = seller.post("/seller/settings/shipping", data=SHIP_OK).get_data(as_text=True)
    line = _before_form(ok, "shipping-msg")
    assert 'class="pc-status pc-status-success mb-3" role="status"' in line and "저장했어요 — 다음 카드부터 이 설정으로 배송비를 재요." in line
    bad = seller.post("/seller/settings/shipping", data=dict(SHIP_OK, vol_divisor="50", business="1", default_mode="sea")).get_data(as_text=True)
    line = _before_form(bad, "shipping-msg")
    assert 'class="pc-status pc-status-danger mb-3" role="alert"' in line and "부피무게 나누는 값은 1000~10000 사이로 적어 주세요." in line
    assert 'name="vol_divisor" class="form-control" min="1000" max="10000" step="1" value="50"' in bad, "적은 값이 사라졌다"
    assert re.search(r'name="business" value="1" checked', bad) and re.search(r'name="default_mode" value="sea" checked', bad)
    for raw in ("abc", "1e999"):
        text = seller.post("/seller/settings/shipping", data=dict(SHIP_OK, vol_divisor=raw)).get_data(as_text=True)
        assert "부피무게 나누는 값은 1000~10000 사이로 적어 주세요." in text and "could not convert" not in text
    # 묶음 배송 견적 부피 — 화면 칸은 0.1~40 인데 음수·nan·inf 가 「저장했어요」로 끝났다.
    for raw in ("-5", "0", "40.1", "nan", "inf", "1e309"):
        text = seller.post("/seller/settings/shipping", data=dict(SHIP_OK, lcl_threshold_cbm=raw)).get_data(as_text=True)
        line = _before_form(text, "shipping-msg")
        assert "묶음 배송 견적 부피는 0.1~40 사이로 적어 주세요." in line and "pc-status-danger" in line, raw
        assert "저장했어요" not in line
    assert "묶음 배송 견적 부피는 숫자로 적어 주세요." in seller.post(
        "/seller/settings/shipping", data=dict(SHIP_OK, lcl_threshold_cbm="abc")).get_data(as_text=True)
    kept = seller.post("/seller/settings/shipping", data=dict(SHIP_OK, lcl_threshold_cbm="40")).get_data(as_text=True)
    assert "저장했어요" in _before_form(kept, "shipping-msg")


def test_19_naver_notice_result_sits_above_the_form(seller):
    html = seller.post("/seller/settings/naver-notice", data={"origin_cn": "중국 본토"}).get_data(as_text=True)
    line = _before_form(html, "naver-notice-msg")
    assert 'role="status"' in line and "pc-status-success" in line and "저장했어요" in line
    long = seller.post("/seller/settings/naver-notice", data={"origin_cn": "가" * 201}).get_data(as_text=True)
    line = _before_form(long, "naver-notice-msg")
    assert 'role="alert"' in line and "pc-status-danger" in line and ("가" * 201) in long


def test_27_store_failure_keeps_the_form_and_says_not_saved(seller, monkeypatch):
    from src.seller_console import market_pick, shipping_engine
    from src.uploaders import naver_notice

    def down(*_a, **_k):
        raise RuntimeError("could not connect to server")
    fail = "저장하지 못했어요. 잠시 후 다시 저장을 눌러 주세요."
    monkeypatch.setattr(shipping_engine, "save_settings", down)
    r = seller.post("/seller/settings/shipping", data=dict(SHIP_OK, vol_divisor="5000"))
    html = r.get_data(as_text=True)
    line = _before_form(html, "shipping-msg")
    assert r.status_code == 200 and 'role="alert"' in line and fail in line and "저장했어요" not in html
    assert 'value="5000"' in html and "could not connect" not in html

    monkeypatch.setattr(naver_notice, "save_settings", down)
    r = seller.post("/seller/settings/naver-notice", data={"origin_cn": "중국 본토"})
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and fail in _before_form(html, "naver-notice-msg") and 'value="중국 본토"' in html and "저장했어요" not in html

    monkeypatch.setattr(market_pick, "save_default", down)
    r = seller.post("/seller/settings", data={"codes": ["coupang"]})
    html = r.get_data(as_text=True)
    line = _before_form(html, "market-settings-msg")
    assert r.status_code == 200 and 'role="alert"' in line and "pc-status-danger" in line and fail in line
    assert "저장했어요" not in html and re.search(r'name="codes" value="coupang" checked', html), "고른 마켓이 풀렸다"
    assert _en("market_settings.json")[fail] == "Could not save. Please press Save again in a moment."


@BROWSER
@pytest.mark.parametrize("width", [390, 820, 1280])
def test_19_saved_line_is_on_screen_without_scrolling(seller, width):
    def act(pg):
        pg.goto("https://kgp.test/seller/settings/shipping")
        pg.fill('input[name="vol_divisor"]', "5000")
        pg.click('[data-role="shipping-settings"] form button[type="submit"]')
        pg.wait_for_selector('[data-role="shipping-msg"]')
        pg.kgp_shot("19-shipping-saved")
        box = pg.evaluate("() => { const r = document.querySelector('[data-role=\"shipping-msg\"]').getBoundingClientRect();"
                          " return {top: r.top, bottom: r.bottom, h: innerHeight, y: scrollY, role: document.querySelector('[data-role=\"shipping-msg\"]').getAttribute('role')}; }")
        return box, pg.evaluate(_OVER), pg.kgp_errors
    box, over, errors = _browser(seller, width, act)
    assert box["role"] == "status" and box["top"] >= 0 and box["bottom"] < box["h"] - 120, box   # 하단 탭 막대 위, 첫 화면 안
    assert over <= 1 and errors == []


# ── 20: 공용 오류 문장 — 번호·원문은 관리자에게만 ─────────────────────────────────────────────

_CASES = """() => {
  const out = {};
  const parse = () => new SyntaxError("Unexpected token '<', \\"<!DOCTYPE \\"... is not valid JSON");
  window._kgpLastHttp = null;
  out.login = kgpFriendlyError(parse());
  out.offline = kgpFriendlyError(new TypeError('Failed to fetch'), '저장하지 못했어요');
  window._kgpLastHttp = {url: '/x', status: 502, text: '<html><head><title>502 Bad Gateway</title></head><body>502 Bad Gateway nginx/1.24</body></html>', at: Date.now()};
  out.gateway = kgpFriendlyError(parse());
  window._kgpLastHttp = {url: '/x', status: 401, text: '{"ok":false,"error":"로그인이 필요합니다."}', at: Date.now()};
  out.unauth = kgpFriendlyError({ok: false, error: '로그인이 필요합니다.'});
  window._kgpLastHttp = null;
  out.server = kgpFriendlyError({ok: false, error: '제목은 255자 안으로 줄여 주세요.'});
  out.flagged = kgpFriendlyError({ok: false, user_message: true, error: '연결 정보를 저장하지 못했어요 — 저희 쪽 문제예요.'});
  out.dev = kgpFriendlyError({ok: false, error: 'KeyError: COUPANG_ACCESS_KEY'});
  out.status = kgpFriendlyError({ok: false, status: 500, error_code: 'E_STORE', error: ''});
  out.admin = document.body.getAttribute('data-kgp-admin');
  return out;
}"""


@BROWSER
def test_20_seller_gets_a_plain_sentence_for_every_failure(seller):
    def act(pg):
        pg.goto("https://kgp.test/seller/listing/word-rules")
        pg.wait_for_function("typeof kgpFriendlyError === 'function'")
        got = pg.evaluate(_CASES)
        pg.evaluate("() => pcToast(kgpFriendlyError(new SyntaxError(\"Unexpected token '<', \\\"<!doctype \\\"... is not valid JSON\")), 'error')")
        link = pg.eval_on_selector(".pc-toast .pc-toast-link", "a => [a.textContent, a.getAttribute('href')]")
        pg.kgp_shot("20-login-toast")
        return got, link, pg.evaluate(_OVER)
    got, link, over = _browser(seller, 390, act)
    assert got["admin"] is None
    assert got["login"] == LOGIN and got["unauth"] == LOGIN
    assert got["offline"] == "저장하지 못했어요 — " + OFFLINE
    assert got["gateway"] == CALM and got["dev"] == CALM and got["status"] == CALM
    assert got["server"] == "제목은 255자 안으로 줄여 주세요."
    assert got["flagged"] == "연결 정보를 저장하지 못했어요 — 저희 쪽 문제예요."
    for text in got.values():
        _clean(str(text))
    assert link == ["로그인", "/auth/login?next=%2Fseller%2Flisting%2Fword-rules"] and over <= 1


@BROWSER
def test_20_admin_still_sees_status_and_reason(admin):
    def act(pg):
        pg.goto("https://kgp.test/seller/listing/word-rules")
        pg.wait_for_function("typeof kgpFriendlyError === 'function'")
        return pg.evaluate(_CASES)
    got = _browser(admin, 1280, act)
    assert got["admin"] == "1"
    assert "502" in got["gateway"] and "Bad Gateway" in got["gateway"], got["gateway"]       # Y6-C C: 숨기는 일반 문구 금지(관리자)
    assert "Failed to fetch" in got["offline"] and "E_STORE" in got["status"]


def test_20_shared_helper_words_are_in_the_english_dictionary():
    shell = _en("_shell.json")
    assert shell[CALM] == "Something went wrong. Please try again in a moment."
    assert shell[OFFLINE] == "Check your internet connection and try again."
    assert shell[LOGIN] == "You have been logged out. Please log in again."
    for ko in (CALM, OFFLINE, LOGIN):
        assert f"kt('{ko}')" in SELLER_JS
    assert '{% if is_admin %} data-kgp-admin="1"{% endif %}>' in _t("_base.html")
    rule = re.search(r"\.pc-toast \.pc-toast-link\s*\{([^}]*)\}", CSS)
    assert rule and "text-decoration: underline" in rule.group(1) and "var(--cream)" in rule.group(1)


# ── 21: 화면마다 붙이던 `e.message` ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("name", ["word_rules.html", "personal_tokens.html", "me.html", "me_delete.html", "pccc.html", "markets_connect.html"])
def test_21_no_browser_error_text_is_glued_to_a_message(name):
    tpl = _t(name)
    for line in tpl.splitlines():
        if re.search(r"\b(e|err)\b(\s*&&\s*\b(e|err)\b)?\.message", line):
            assert "console." in line, f"{name}: 브라우저 오류 원문을 화면 문장에 붙인다 — {line.strip()[:140]}"
    for gone in ("요청 실패: ", "네트워크 오류 — ' +", "서버 응답을 읽지 못했어요 (HTTP", "서버가 ' + resp.status"):
        assert gone not in tpl, f"{name}: {gone}"


def test_21_fixed_sentences_have_english():
    page, tokens, gone = _en("my_page.json"), _en("personal_tokens.json"), _en("account_delete.json")
    me, tok, bye = _t("me.html"), _t("personal_tokens.html"), _t("me_delete.html")
    for ko in ("저장하지 못했어요. 인터넷 연결을 확인하고 다시 눌러 주세요.", "저장하지 못했어요. 잠시 후 다시 눌러 주세요.",
               "지우지 못했어요. 인터넷 연결을 확인하고 다시 눌러 주세요.", "지우지 못했어요. 잠시 후 다시 눌러 주세요."):
        assert f"tx('{ko}')" in me and page[ko] and not re.search("[가-힣]", page[ko])
    for ko in ("연결 키를 만들지 못했어요. 인터넷 연결을 확인하고 다시 눌러 주세요.", "지우지 못했어요. 인터넷 연결을 확인하고 다시 눌러 주세요."):
        assert f"tx('{ko}')" in tok and tokens[ko]
    for ko in (CALM, OFFLINE):
        assert f"tx('{ko}')" in bye and gone[ko]
    assert "(d && d.error) || '{{ tx('저장하지 못했어요. 잠시 후 다시 눌러 주세요.') }}'" in me      # 서버가 준 한국어 사유는 그대로


@BROWSER
def test_21_word_rules_offline_toast_is_plain(seller):
    def act(pg):
        pg.goto("https://kgp.test/seller/listing/word-rules")
        pg.wait_for_function("typeof saveRules === 'function'")
        pg.click("#saveBtn")
        pg.wait_for_selector(".pc-toast")
        pg.kgp_shot("21-word-rules-offline")
        return _toasts(pg), pg.kgp_errors
    toasts, errors = _browser(seller, 390, act, lambda m, p: "abort" if m == "POST" else None)
    assert toasts == ["규칙을 저장하지 못했어요 — " + OFFLINE] and errors == []


# ── 22: 마켓 연결 저장 — 「RuntimeError: … COUPANG_ACCESS_KEY」 ────────────────────────────────

STORE_FAIL = "연결 정보를 저장하지 못했어요 — 저희 쪽 문제예요. 잠시 후 다시 저장해 주세요. 계속되면 문의해 주세요."


def test_22_store_failure_is_ours_and_carries_no_developer_words(seller, admin, monkeypatch):
    from src.seller_console import market_credentials as mc

    def down(*_a, **_k):
        raise RuntimeError("저장한 값이 다시 읽히지 않습니다(3칸: COUPANG_ACCESS_KEY, COUPANG_SECRET_KEY, COUPANG_VENDOR_ID)")
    monkeypatch.setattr(mc, "save", down)
    body = {"values": {"COUPANG_ACCESS_KEY": "a", "COUPANG_SECRET_KEY": "b", "COUPANG_VENDOR_ID": "A00012345"}}
    r = seller.post("/seller/markets/connect/coupang", json=body)
    d = r.get_json()
    assert r.status_code == 500 and d["ok"] is False and d["user_message"] is True
    assert d["error"] == STORE_FAIL, d["error"]
    assert "인터넷" not in d["error"], "우리 저장 실패를 인터넷 탓으로 돌렸다"
    seen = admin.post("/seller/markets/connect/coupang", json=body).get_json()["error"]
    assert seen.startswith(STORE_FAIL) and "RuntimeError" in seen and "COUPANG_ACCESS_KEY" in seen
    assert _en("markets_connect_server.json")[STORE_FAIL].startswith("We could not save your connection details.")


def test_22_post_json_tells_offline_from_our_side_without_numbers():
    tpl = _t("markets_connect.html")
    fn = re.search(r"async function postJson\(url, payload\) \{.*?\n\}", tpl, re.S).group(0)
    code = "\n".join(line for line in fn.splitlines() if not line.strip().startswith("//") and "console.warn" not in line)
    assert f"new Error('{{{{ tx('{OFFLINE}') }}}}')" in code and f"error: '{{{{ tx('{CALM}') }}}}'" in code
    assert "err.message" not in code and "resp.status +" not in code and "text.replace" not in code
    assert "user_message" in code and "status: resp.status" in code
    en = _en("markets_connect.json")
    assert en[OFFLINE] and en[CALM] and "서버에 닿지 못했어요 — 응답이 오지 않았습니다 (" not in en


# ── 23: 주문 — 「원인: 응답 파싱에 실패했습니다. · 조치: …」 ───────────────────────────────────

def test_23_orders_script_has_no_operator_prefixes_or_raw_errors():
    code = "\n".join(re.sub(r"\s//\s.*$", "", line) for line in ORDERS_JS.splitlines()
                     if not line.strip().startswith(("//", "*", "/*")))                                  # 주석은 화면에 안 나온다
    for gone in ("원인: ", "조치: ", "응답 파싱에 실패", "내부 오류입니다", "동기화 요청 실패", "네트워크를 확인한 뒤", "네트워크 상태를 확인한 뒤"):
        assert gone not in code, gone
    for line in code.splitlines():
        if re.search(r"\b(e|error)\.message", line) and "console." not in line:
            assert "String(error.message)" in line or "setModalFeedback(\"bulkTrackingModalFeedback\", \"warning\", error.message)" in line, line.strip()
    assert 'const ORDER_STATUS_FAIL = kt("상태를 바꾸지 못했어요. 잠시 후 다시 눌러 주세요.");' in ORDERS_JS
    assert 'const ORDER_SYNC_FAIL = kt("주문을 가져오지 못했어요. 잠시 후 다시 눌러 주세요.");' in ORDERS_JS
    assert f'const ORDER_OFFLINE = kt("{OFFLINE}");' in ORDERS_JS


@BROWSER
@pytest.mark.parametrize("answer,want", [
    (BAD_GATEWAY, "상태를 바꾸지 못했어요. 잠시 후 다시 눌러 주세요."),
    ("abort", OFFLINE),
    ((200, "text/html", "<html></html>"), "저장 결과를 확인하지 못했어요. 주문 목록을 새로고침해 확인해 주세요."),
])
def test_23_status_failure_is_one_plain_sentence_shown_once(seller, orders_mem, answer, want):
    orders_mem.rows.append(_order("R3E-1001", "paid"))

    def act(pg):
        pg.goto("https://kgp.test/seller/orders")
        pg.wait_for_function("typeof openStatusPrompt === 'function' && typeof bootstrap !== 'undefined'")
        pg.evaluate("openStatusPrompt('coupang', 'R3E-1001', 'paid')")
        pg.wait_for_selector("#statusModal.show")
        pg.click("#statusSaveButton")
        pg.wait_for_selector("#statusModalFeedback:not(.d-none)")
        pg.wait_for_function("!document.getElementById('statusSaveButton').disabled")
        pg.kgp_shot("23-status-fail")
        return pg.inner_text("#statusModalFeedback").strip(), _toasts(pg), pg.evaluate(_OVER), pg.kgp_errors
    said, toasts, over, errors = _browser(seller, 390, act, lambda m, p: answer if (m == "POST" and p.endswith("/status")) else None)
    assert said == want, said
    assert toasts == [], f"창 안과 토스트에 두 번 떴다: {toasts}"
    assert over <= 1 and errors == []


@BROWSER
@pytest.mark.parametrize("answer,want", [(BAD_GATEWAY, "주문을 가져오지 못했어요. 잠시 후 다시 눌러 주세요."), ("abort", OFFLINE)])
def test_23_sync_failure_is_plain(seller, orders_mem, answer, want):
    def act(pg):
        pg.goto("https://kgp.test/seller/orders")
        pg.wait_for_function("typeof runOrderSync === 'function'")
        pg.evaluate("runOrderSync(false)")
        pg.wait_for_selector(".pc-toast")
        return _toasts(pg)
    toasts = _browser(seller, 390, act, lambda m, p: answer if (m == "POST" and "/orders/sync" in p) else None)
    assert toasts == [want], toasts


# ── 24: 「AI로 다듬기」 실패 줄 ───────────────────────────────────────────────────────────────

AI_NOTE = "AI가 지금 답하지 못했어요. 자동으로 만든 이름을 그대로 뒀어요 — 잠시 후 다시 눌러 주세요."


def test_24_rewrite_failure_note_is_plain_and_raw_line_is_separate():
    from src.uploaders.coupang_title import llm_rewrite

    def boom(_prompt):
        raise RuntimeError("OPENAI_API_KEY 없음")
    rule = {"name": "예시 캔버스 토트백", "parts": {"brand": "", "type": "토트백", "attrs": []}}
    out = llm_rewrite({"title_ko": "캔버스 토트백"}, rule, call=boom)
    assert out["name"] == "예시 캔버스 토트백" and out["note"] == AI_NOTE
    assert out["note_admin"].startswith("AI 다듬기 실패 — ") and "OPENAI_API_KEY" in out["note_admin"]
    empty = llm_rewrite({"title_ko": "캔버스 토트백"}, rule, call=lambda _p: "")
    assert empty["note"] == "AI가 빈 답을 줬어요 — 자동으로 만든 이름을 그대로 뒀어요" and "규칙안" not in empty["note"]


def test_24_raw_line_reaches_the_admin_only(seller, admin, monkeypatch):
    from src.uploaders import coupang_title

    def boom(_prompt):
        raise RuntimeError("OPENAI_API_KEY 없음")
    monkeypatch.setattr(coupang_title, "_openai_call", boom)
    item_id = _item("캔버스 토트백 베이지", "두꺼운 면 캔버스로 만든 토트백입니다.")
    d = seller.get(f"/seller/collect/preview/{item_id}/coupang-name?llm=1").get_json()
    assert d["ok"] and d["note"] == AI_NOTE and "note_admin" not in d
    assert "OPENAI" not in json.dumps(d, ensure_ascii=False) and "HTTP" not in d["note"]
    from src.seller_console import collect_history_store as ch
    owned = ch.append(source="extension", url="https://www.example-shop.com/products/t2", title="캔버스 토트백 베이지", image="",
                      price="58.00", currency="USD", seller_id="owner-1", extra={"title_ko": "캔버스 토트백 베이지"})
    owned = owned if isinstance(owned, str) else owned["id"]
    seen = admin.get(f"/seller/collect/preview/{owned}/coupang-name?llm=1").get_json()
    assert seen["note"] == AI_NOTE and seen["note_admin"].startswith("AI 다듬기 실패 — ")
    tpl = _t("collect_preview.html")
    assert "if (d.note_admin) h += '<div class=\"text-muted\" data-role=\"cpn-note-admin\">관리자: ' + esc(d.note_admin) + '</div>';" in tpl


# ── 25: 서류함 — 지난 서류를 받고 「보류가 풀려요」 ─────────────────────────────────────────────

def test_25_expired_or_repeated_document_is_refused(seller):
    from src.seller_console import user_docs
    kind = next(iter(user_docs.KINDS))
    r = seller.post("/seller/me/docs", json={"kind": kind, "number": "R3E-2001", "valid_until": "2001-01-01"})
    assert r.status_code == 400 and r.get_json() == {"ok": False, "error": "유효기간이 이미 지났어요. 날짜를 확인해 주세요."}
    assert not [d for d in user_docs.list_docs(SELLER) if d["number"] == "R3E-2001"]
    first = seller.post("/seller/me/docs", json={"kind": kind, "number": "R3E-2002", "valid_until": "2999-01-01"})
    assert first.status_code == 200
    doc_id = first.get_json()["doc"]["id"]
    try:
        again = seller.post("/seller/me/docs", json={"kind": kind, "number": " R3E-2002 "})
        assert again.status_code == 400 and again.get_json()["error"] == "이미 넣은 서류예요."
        assert len([d for d in user_docs.list_docs(SELLER) if d["number"] == "R3E-2002"]) == 1
    finally:
        user_docs.delete_doc(SELLER, doc_id)
    back = seller.post("/seller/me/docs", json={"kind": kind, "number": "R3E-2002"})       # 지운 뒤에는 다시 넣을 수 있다
    assert back.status_code == 200
    user_docs.delete_doc(SELLER, back.get_json()["doc"]["id"])


def test_25_date_field_starts_today_and_new_reasons_have_english(seller):
    from src.seller_console import user_docs
    html = seller.get("/seller/me").get_data(as_text=True)
    assert f'id="docUntil" type="date" min="{user_docs._today()}"' in html
    en = _en("my_page.json")
    assert en["유효기간이 이미 지났어요. 날짜를 확인해 주세요."] and en["이미 넣은 서류예요."]


# ── 26: 터무니없는 숫자 ───────────────────────────────────────────────────────────────────────

def test_26_order_cost_has_a_ceiling(seller, orders_mem):
    orders_mem.rows.append(_order("R3E-3001", "paid"))
    r = seller.post("/seller/orders/coupang/R3E-3001/cost", json={"cost": "999999999999", "url": ""})
    assert r.status_code == 400 and r.get_json()["error"] == "원가가 너무 커요. 숫자를 확인해 주세요."
    r = seller.post("/seller/orders/coupang/R3E-3001/cost", json={"cost": "100000001", "url": ""})
    assert r.status_code == 400 and r.get_json()["error"] == "원가가 너무 커요. 숫자를 확인해 주세요."
    r = seller.post("/seller/orders/coupang/R3E-3001/cost", json={"cost": "100000000", "url": ""})
    assert "너무 커요" not in str(r.get_json().get("error") or "")
    assert 'name="cost" type="number" min="1" step="1" max="100000000"' in _t("orders.html")
    assert 'Number(amount) > 100000000) { error.textContent = kt("원가가 너무 커요. 숫자를 확인해 주세요.");' in ORDERS_JS


def test_26_preview_price_has_a_ceiling_but_collected_value_passes(seller):
    item_id = _item()
    r = seller.post(f"/seller/collect/preview/{item_id}/save", json={"title": "캔버스 토트백", "price": "99999999999999999999", "currency": "USD"})
    assert r.status_code == 400 and r.get_json() == {"ok": False, "error": "가격이 너무 커요. 숫자를 확인해 주세요.", "field": "price"}
    assert seller.post(f"/seller/collect/preview/{item_id}/save",
                       json={"title": "캔버스 토트백", "price": "10000000", "currency": "USD"}).status_code == 200
    from src.seller_console import collect_history_store as ch
    big = ch.append(source="extension", url="https://www.example-shop.com/products/big", title="큰 가격", image="", price="25000000",
                    currency="KRW", seller_id=SELLER, extra={"title_ko": "큰 가격", "price": "25000000", "currency": "KRW"})
    big = big if isinstance(big, str) else big["id"]
    kept = seller.post(f"/seller/collect/preview/{big}/save", json={"title": "큰 가격 상품", "price": "25000000", "currency": "KRW"})
    assert kept.status_code == 200, "수집 때 값 그대로인데 막았다"
    # 상한은 통화마다 다르다 — 원·엔은 한 단위가 작아서 천만을 넘는 값도 맞는 값이다.
    for price, currency, code in (("25000001", "KRW", 200), ("12000000", "JPY", 200), ("1000000001", "KRW", 400),
                                  ("1000000001", "JPY", 400), ("10000001", "USD", 400), ("10000001", "CNY", 400)):
        r = seller.post(f"/seller/collect/preview/{item_id}/save", json={"title": "캔버스 토트백", "price": price, "currency": currency})
        assert r.status_code == code, (price, currency, r.get_json())
        if code == 400:
            assert r.get_json() == {"ok": False, "error": "가격이 너무 커요. 숫자를 확인해 주세요.", "field": "price"}
    # 칸에는 통화를 모르는 고정 상한을 두지 않는다 — 넘쳤을 때는 저장 응답의 문장이 말한다.
    assert 'step="0.01" min="0" class="form-control" id="editPrice"' in _t("collect_preview.html")


# ── 28: 없는 상품 화면 — 목록으로 가는 길이 먼저 ───────────────────────────────────────────────

def test_28_missing_product_leads_to_the_list_first(seller, admin):
    html = seller.get("/seller/collect/preview/deadbeef0000").get_data(as_text=True)
    body = html[html.index('data-role="preview-missing"'):]
    body = body[:body.index("</main>")]
    assert "다른 계정으로 담은 상품이면 그 계정으로 로그인해야 보여요." in body
    assert "수집한 상품 목록에서 먼저 찾아보고, 없으면 같은 상품 페이지에서 다시 수집해 주세요." in body
    first, second = body.index('data-role="preview-missing-list"'), body.index('data-role="preview-missing-recollect"')
    assert first < second
    assert re.search(r'<a href="/seller/collect/history" class="btn btn-cta" data-role="preview-missing-list"', body)
    assert re.search(r'<a href="/seller/collect" class="btn btn-ghost" data-role="preview-missing-recollect"', body)
    assert body.count("btn-cta") == 1, "주황 주 단추는 하나"
    for dev in ("수집 실패", "서버 저장 미완", "항목 ID", "deadbeef0000"):
        assert dev not in body, dev
    assert "deadbeef0000" in admin.get("/seller/collect/preview/deadbeef0000").get_data(as_text=True).split('data-role="preview-missing-id"')[1][:120]


@BROWSER
@pytest.mark.parametrize("width", [390, 820, 1280])
def test_28_missing_page_fits_and_buttons_are_tall_enough(seller, width):
    def act(pg):
        pg.goto("https://kgp.test/seller/collect/preview/deadbeef0000")
        pg.wait_for_selector('[data-role="preview-missing-list"]')
        pg.kgp_shot("28-missing")
        sizes = pg.eval_on_selector_all('[data-role="preview-missing-list"], [data-role="preview-missing-recollect"]',
                                        "els => els.map(e => Math.round(e.getBoundingClientRect().height))")
        return sizes, pg.evaluate(_OVER), pg.kgp_errors
    sizes, over, errors = _browser(seller, width, act)
    assert over <= 1 and errors == []
    if width == 390:
        assert all(h >= 44 for h in sizes), sizes
