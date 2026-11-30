"""오너 11-29 감독 — 계약.

1. 판매권한 사실 확정(읽기만): 주소록 줄에서 주소 글자·전화는 빠지고 국내/해외 구분만 · 판정 · 전수 집계 걸음(조회만).
2. 판매 재개 헛두드림 막기: 첫 1건 실패 → 멈춤 · 같은 사유 연속 5건 → 멈춤(남은 건 안 보냄) · 사람 말 안내 ·
   권한 없음이면 「판매 재개」 잠금 · 「1건만 시험」은 한 건만 · 성공하면 풀림.
3. 켤 목록에 새는 것: MEMO(짧은 이름)+향수 단서 = Memo Paris(등록 사전검증과 같은 함수) · 실측 가격비 0.5~2 밖 = 「실측 가격 이상」 ·
   품목 주의(향수·화장품·건강식품) 묶음.
4. 「다시 가져오기」 결과 요약에 실패 사유 칸이 늘 있다.
"""
from __future__ import annotations

import pytest


@pytest.fixture
def state(monkeypatch):
    s = {}
    import src.db.image_translate_queue_pg as st
    monkeypatch.setattr(st, "state_get", lambda k: s.get(k))
    monkeypatch.setattr(st, "state_set", lambda k, v: s.__setitem__(k, v))
    return s


AUTH = ("deliveryInfo.claimDeliveryInfo.shippingAddressId · NotValid.address.overseas.salesAuthority · "
        "「해외상품 판매권한을 신청하셔야 해외 출고지 및 반품/교환지를 설정할 수 있습니다.」")


def _plan(state, n):
    from src.services import smartstore_relist as SR
    rows = [{"origin_no": f"o{i}", "channel_no": f"c{i}", "name": f"상품 {i}", "action": "on", "tier": 4, "modified": "2026-06-01",
             "our_reason": "기록 없음", "sale_price": 100000, "margin": 30.0, "sold_ss": 0, "sold_cp": 0} for i in range(n)]
    state[SR._PLAN_KEY.format("chezgoga")] = {"at": __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat(), "rows": rows, "on": n, "skip": 0, "limit": 1000,
                                               "room": 597, "now_count": 403, "read": n, "total": n, "complete": True, "by_reason": {},
                                               "tiers": {}, "status_counts": {}, "price_diff": 0, "views_note": ""}
    return SR


class _Up:
    def count_products(self, statuses):
        return 0


def _go(SR, monkeypatch, runner, n, *, probe=False):
    from src.utils import bg_job
    monkeypatch.setattr(bg_job, "start", lambda name, fn: (True, {}))
    import src.uploaders.naver_uploader as N
    monkeypatch.setattr(N, "NaverSmartStoreUploader", lambda account=None: _Up())
    d = SR.start("chezgoga", 1 if probe else n, "owner", probe=probe)
    assert d["ok"], d
    SR._run("chezgoga", runner)
    return SR.run_state("chezgoga")


# ── 2. 헛두드림 막기 ──────────────────────────────────────────────────────────

def test_first_failure_stops_after_one_with_raw_on_top(state, monkeypatch):
    SR = _plan(state, 10)
    sent = []

    def runner(o):
        sent.append(o)
        return {"ok": False, "raw": AUTH}
    r = _go(SR, monkeypatch, runner, 10)
    assert sent == ["o0"]                                           # 1건만 보냄
    assert r["state"] == "stopped" and r["halt"] == "first_fail"
    assert r["halt_raw"].startswith("deliveryInfo") and "salesAuthority" in r["halt_raw"]
    assert r["halt_line"] == "셰고가에 해외상품 판매권한이 없어요 — 스마트스토어센터 판매자 정보 > 상품판매권한 신청"
    assert r["tally"] == "1건 보냄 · 성공 0 · 실패 1 · 안 보냄 9"


def test_same_reason_five_in_a_row_stops_and_leaves_rest(state, monkeypatch):
    SR = _plan(state, 20)
    sent = []

    def runner(o):
        sent.append(o)
        if len(sent) == 1:
            return {"ok": True}
        return {"ok": False, "raw": f"상품 {o} — NotValid.stockQuantity 재고 수량이 0입니다"}
    r = _go(SR, monkeypatch, runner, 20)
    assert len(sent) == 6 and r["halt"] == "same_reason"            # 성공 1 + 같은 사유 실패 5 → 멈춤
    assert r["tally"] == "6건 보냄 · 성공 1 · 실패 5 · 안 보냄 14"
    assert "연속 5건" in r["halt_why"] and "NotValid.stockQuantity" in r["halt_raw"]


def test_mixed_reasons_do_not_stop(state, monkeypatch):
    SR = _plan(state, 8)
    codes = ["NotValid.a", "NotValid.b"]
    sent = []

    def runner(o):
        sent.append(o)
        if len(sent) == 1:
            return {"ok": True}
        return {"ok": False, "raw": codes[len(sent) % 2]}
    r = _go(SR, monkeypatch, runner, 8)
    assert len(sent) == 8 and r["state"] == "finished" and not r.get("halt")


def test_sales_authority_locks_button_probe_sends_one_and_success_unlocks(state, monkeypatch):
    SR = _plan(state, 5)
    _go(SR, monkeypatch, lambda o: {"ok": False, "raw": AUTH}, 5)
    a = SR.authority("chezgoga")
    assert a["locked"] and "해외상품 판매권한이 없어요" in a["line"] and "salesAuthority" in a["raw"]
    d = SR.start("chezgoga", 5, "owner")
    assert d["ok"] is False and d["locked"] and "상품판매권한 신청" in d["error"]   # 잠금 — 보내지 않음
    assert SR.start("chezgoga", 5, "owner", probe=True)["ok"] is False             # 1건 시험은 confirm=1만
    sent = []

    def ok(o):
        sent.append(o)
        return {"ok": True}
    r = _go(SR, monkeypatch, ok, 5, probe=True)
    assert sent == ["o0"] and r["total"] == 1 and r["probe"]                       # 한 건만
    assert SR.authority("chezgoga")["locked"] is False                              # 성공 → 풀림


def test_relist_screen_shows_halt_on_top_and_locked_button(state, monkeypatch):
    SR = _plan(state, 3)
    _go(SR, monkeypatch, lambda o: {"ok": False, "raw": AUTH}, 3)
    monkeypatch.setenv("SELLER_CONSOLE_AUTH", "0")
    from src.order_webhook import app
    import src.seller_console.views as V
    monkeypatch.setattr(V, "_is_admin_user", lambda: True)
    with app.test_client() as c:
        h = c.get("/seller/admin/smartstore-relist?store=chezgoga", headers={"Accept": "text/html"}).get_data(as_text=True)
    top = h.index('data-role="rl-halt"')
    assert top < h.index('data-role="rl-actions"')                                  # 화면 맨 위
    assert "해외상품 판매권한이 없어요" in h and "네이버 응답 원문" in h
    assert "판매 재개 잠김" in h and 'data-role="rl-probe"' in h


# ── 3. 켤 목록에 새는 것 ──────────────────────────────────────────────────────

def test_memo_short_name_with_perfume_cue_is_memo_paris_everywhere(monkeypatch):
    from src.services import risk_gate as RG
    W = ["Memo Paris", "memoparis", "메모파리", "nike"]
    assert RG.blacklist_words("MEMO Odéon 30ml", W) == ["Memo Paris"]
    assert RG.blacklist_words("MEMO Odéon", W, context="화장품/미용>향수>여성향수") == ["Memo Paris"]
    assert RG.blacklist_words("Memo Pad 50 sheets", W) == [] and RG.blacklist_words("메모지 30매", W) == []
    monkeypatch.setattr(RG, "active_blacklist", lambda: W)
    hit = [h for h in RG.scan({"title_ko": "MEMO Odéon 오 드 퍼퓸 30ml"})["hits"] if h["key"] == "blacklist"]
    assert hit and hit[0]["grade"] == "hold" and "Memo Paris" in hit[0]["why"]       # 등록 사전검증도 같은 함수
    assert not [h for h in RG.scan({"title_ko": "메모 펜 세트"})["hits"] if h["key"] == "blacklist"]


def test_relist_judge_blocks_memo_and_odd_price(monkeypatch):
    monkeypatch.setenv("MARKET_COMMISSION_PCT_SMARTSTORE", "5.5")
    from src.services import smartstore_relist as SR
    row = {"origin_no": "o1", "channel_no": "c1", "name": "MEMO Odéon 30ml", "sale_price": 300000, "category": "화장품/미용>향수>여성향수"}
    j = SR._judge_row(row, None, {}, [], ["Memo Paris", "memoparis"], [], None)
    assert "brand" in j["exclude"] and j["exclude_detail"][j["exclude"].index("brand")] == "Memo Paris"
    L = {"cost": 28.0, "currency": "USD", "src": "소싱처 실측", "updated": "2026-11-28",
         "prev": {"cost": 190.0, "currency": "USD", "src": "볼트 소싱맵"}}
    assert SR.price_ratio(L) == pytest.approx(28 / 190)
    j2 = SR._judge_row({**row, "name": "Odéon 향 30ml", "category": ""}, None, {}, [], [], [], L)
    assert "price_odd" in j2["exclude"] and "0.15배" in j2["exclude_detail"][j2["exclude"].index("price_odd")]
    assert SR.REASON_KO["price_odd"] == "실측 가격 이상(확인 필요)"
    L2 = {**L, "cost": 180.0}
    assert "price_odd" not in SR._judge_row({**row, "name": "x"}, None, {}, [], [], [], L2)["exclude"]


def test_ledger_keeps_old_cost_beside_live(monkeypatch):
    from src.services import relist_ledger as RL
    idx = {"ch:c1": {"소싱처 실측": {"cost": 28.0, "currency": "USD", "src": "소싱처 실측"},
                     "볼트 소싱맵": {"cost": 190.0, "currency": "USD", "src": "볼트 소싱맵", "url": "https://x"}}}
    f = RL.find(idx, {"channel_no": "c1"})
    assert f["cost"] == 28.0 and f["prev"]["cost"] == 190.0 and f["url"] == "https://x"


def test_policy_categories_count_on_rows():
    from src.services import smartstore_relist as SR
    rows = [{"action": "on", "channel_no": "1", "name": "Pleuvoir Hinoki EDP 50ml", "category": ""},
            {"action": "on", "channel_no": "2", "name": "x", "category": "화장품/미용>향수>남성향수"},
            {"action": "on", "channel_no": "3", "name": "크림", "category": "화장품/미용>스킨케어>크림"},
            {"action": "on", "channel_no": "4", "name": "오메가3", "category": "식품>건강식품>영양제"},
            {"action": "on", "channel_no": "5", "name": "Cloud7 Collar", "category": "생활/건강>반려동물"},
            {"action": "skip", "channel_no": "6", "name": "EDP", "category": ""}]
    p = SR.policy_on(rows)
    assert p["n"] == 4 and p["by"] == {"향수": 2, "화장품": 1, "건강식품": 1}
    assert {r["channel_no"]: r["by"] for r in p["rows"]} == {"1": "이름 낱말", "2": "카테고리", "3": "카테고리", "4": "카테고리"}


# ── 1. 판매권한 사실 확정(읽기만) ──────────────────────────────────────────────

def test_address_book_entry_drops_address_text_keeps_kind():
    from src.services import ss_address_audit as A
    e = {"addressBookNo": 1234, "name": "일본 출고지", "addressType": "RELEASE", "overseasAddress": True,
         "baseAddress": "東京都 1-2-3", "detailAddress": "101", "postalCode": "100-0001", "phoneNumber1": "010-1234-5678"}
    r = A.book_entry(e)
    assert r["id"] == "1234" and r["name"] == "일본 출고지" and r["kind"] == "RELEASE" and r["overseas"] is True
    flat = str(r)
    assert "東京" not in flat and "100-0001" not in flat and "010" not in flat


class _FakeNaver:
    def __init__(self):
        self.calls = []

    def _api_request(self, method, path, data=None):
        self.calls.append((method, path))
        if path.startswith("/v1/seller/addressbooks"):
            return {"addressBooks": [{"addressBookNo": 11, "name": "국내", "overseasAddress": False},
                                     {"addressBookNo": 22, "name": "일본", "overseasAddress": True}], "totalElements": 2}
        if path == "/v1/products/search":
            s = data["productStatusTypes"][0]
            base = 100 if s == "SALE" else 200
            return {"totalElements": 2, "contents": [{"originProductNo": base + i, "channelProducts": [
                {"channelProductNo": base + i + 1000, "statusType": s, "name": f"{s}{i}"}]} for i in range(2)]}
        if path.startswith("/v2/products/origin-products/"):
            no = int(path.rsplit("/", 1)[1])
            sid = 11 if no < 200 else 22
            return {"originProduct": {"deliveryInfo": {"deliveryType": "DELIVERY", "deliveryAttributeType": "NORMAL",
                                                       "claimDeliveryInfo": {"shippingAddressId": sid, "returnAddressId": sid}}}}
        return {"error": "?"}


def test_ssaddr_reads_only_and_verdict_domestic_vs_overseas(state, monkeypatch):
    from src.services import ss_address_audit as A
    up = _FakeNaver()
    d = A.build("chezgoga", up=up, start=False)
    assert all(m in ("GET", "POST") for m, _ in up.calls)
    assert all(p == "/v1/products/search" for m, p in up.calls if m == "POST")     # POST는 목록 조회만(전송 0)
    assert [r["id"] for r in d["book"]["rows"]] == ["11", "22"]
    s = d["samples"]["SALE"]["rows"][0]
    assert s["ship_id"] == "11" and s["return_id"] == "11" and s["delivery_type"] == "DELIVERY"
    v = d["verdict"]
    assert v["sale"]["by_kind"] == {"국내 출고지·반품지": 2} and v["suspension"]["by_kind"] == {"해외 출고지·반품지": 2}
    # 전수 집계 걸음(조회만) — 목록 → 상품마다 1번
    rec = {"store": "chezgoga", "phase": "list", "status_i": 0, "page_next": 1, "targets": [], "cursor": 0, "counts": {}}
    import time
    while rec.get("state") not in ("done", "failed"):
        rec = A._step("k", rec, time.time() + 5, up=up)
    assert rec["state"] == "done" and rec["counts"] == {"SALE": {"11|11": 2}, "SUSPENSION": {"22|22": 2}}
    v2 = A.verdict(d["book"], d["samples"], rec)
    assert v2["suspension"]["src"] == "전수" and v2["suspension"]["top"][0]["ship_name"] == "일본"


def test_ssaddr_without_kind_field_says_unknown():
    from src.services import ss_address_audit as A
    book = {"ok": True, "rows": [{"id": "1", "name": "a", "overseas": None}], "field_names": ["name", "adType"]}
    v = A.verdict(book, {"SALE": {"rows": [{"ship_id": "1", "return_id": "1"}]}}, {})
    assert "판정 못 함" in v["lines"][0] and v["sale"]["by_kind"] == {"구분 모름": 1}


def test_ssaddr_registered_in_diag_and_vault_copy():
    from src.services.diag_export import NAMES, _BUILDERS
    assert "ssaddr" in NAMES and "ssaddr" in _BUILDERS
    from src.services import durable_job as DJ
    assert DJ._KIND_MODULES["ss_addr_census"] == "src.services.ss_address_audit"


# ── 4. 다시 가져오기 결과 요약 ────────────────────────────────────────────────

def test_refetch_summary_always_has_reason():
    from src.services.oneshot_ops import refetch_summary
    assert refetch_summary({"ok": True, "saved": True})["reason"] == ""
    assert refetch_summary({"ok": False, "reason": "아마존 화면을 읽지 못했어요"})["reason"].startswith("아마존")
    assert refetch_summary({"ok": False, "saved": False})["reason"] == "저장 못 함(행 쓰기 실패)"
    assert refetch_summary({"ok": False})["reason"] == "사유 원문 없음"
    assert refetch_summary({"ok": False, "error": "상품을 찾지 못했어요."})["reason"] == "상품을 찾지 못했어요."


def test_relist_diag_carries_auth_policy_price_odd_and_unmeasured_split(state, monkeypatch):
    SR = _plan(state, 3)
    rows = state[SR._PLAN_KEY.format("chezgoga")]["rows"]
    rows[0].update(name="MEMO Odéon 30ml", category="화장품/미용>향수>여성향수", src_url="https://www.amazon.com/dp/B0X", cost_live=False)
    rows[1].update(src_url="https://shop.example.com/products/a", cost_live=False)
    rows[2].update(src_url="https://shop.example.com/products/b", cost_live=True)
    rows.append({"channel_no": "c9", "origin_no": "o9", "name": "x", "action": "skip", "exclude": ["price_odd"],
                 "exclude_detail": ["실측 28 USD ÷ 장부 190 USD = 0.15배"]})
    _go(SR, monkeypatch, lambda o: {"ok": False, "raw": AUTH}, 3)
    from src.services import diag_export as D
    d = D._relist("chezgoga")
    assert d["auth"]["locked"] and d["run"]["fail_by_code"] == [["NotValid.address.overseas.salesAuthority", 1]]
    from src.services.diag_export import sanitize
    assert sanitize(d["run"])["fail_by_code"] == [["NotValid.address.overseas.salesAuthority", 1]]   # 지우개가 칸째 안 지움
    assert d["run"]["done_n"] == 1 and "targets" not in d["run"] and "done" not in d["run"]
    assert d["policy_on"]["by"] == {"향수": 1}
    assert [x["channel_no"] for x in d["price_odd"]] == ["c9"] and d["memo_rows"][0]["channel_no"] == "c0"
    assert d["on_unmeasured_by_src"]["by"] == {"아마존": 1, "Shopify 가게": 1}


def test_measured_sample_or_other_volume_is_dropped_back_to_ledger(monkeypatch):
    """운영 11-29: MEMO 30ml 10줄이 견본 주소(`…-vial-sample-5ml` 28 USD · `…-sample-1-5ml` 8 USD)로 실측돼 켤 목록에 — 실측 버림."""
    monkeypatch.setenv("MARKET_COMMISSION_PCT_SMARTSTORE", "5.5")
    from src.services import smartstore_relist as SR
    assert SR.live_mismatch("메모 오데옹 Odéon 오 드 퍼퓸 30ml", "https://us.memoparis.com/products/odeon-luxurious-vial-sample-5ml") == "실측 주소가 견본(sample·vial)"
    assert SR.live_mismatch("메모 오데옹 로즈버드 30ml", "https://us.memoparis.com/products/odeon-rosebud-eau-de-parfum-75ml").startswith("용량 다름")
    assert SR.live_mismatch("메모 오션 레더 30ml", "https://us.memoparis.com/products/ocean-leather-eau-de-parfum-30ml") == ""
    assert SR.live_mismatch("Cloud7 Collar", "https://cloud7.de/products/x") == ""
    row = {"origin_no": "o1", "channel_no": "c1", "name": "Odéon 오 드 퍼퓸 30ml", "sale_price": 300000, "category": ""}
    L = {"cost": 28.0, "currency": "USD", "src": "소싱처 실측", "updated": "2026-11-28",
         "url": "https://us.memoparis.com/products/odeon-luxurious-vial-sample-5ml",
         "prev": {"cost": 190.0, "currency": "USD", "src": "볼트 소싱맵", "updated": "2026-11-18"}}
    j = SR._judge_row(row, None, {}, [], [], [], L)
    assert j["cost"] == 190.0 and j["cost_live"] is False and "price_odd" not in j["exclude"]
    assert j["cost_note"].startswith("실측 버림 — 실측 주소가 견본") and "현재가 미확인" in j["cost_note"]
    j2 = SR._judge_row(row, None, {}, [], [], [], {**L, "prev": None})
    assert j2["cost"] is None                                        # 옛 원가도 없으면 원가 모름(지어내지 않음)


# ── 4. 아마존 다시 가져오기 — 한 손님 세션 ─────────────────────────────────────

WALL = ('<html><form method="get" action="/errors/validateCaptcha"><input type="hidden" name="amzn" value="A1"/>'
        '<input type="hidden" name="amzn-r" value="/dp/B0C38WV1F6"/><button>Continue shopping</button></form></html>')


class _Resp:
    def __init__(self, code, text):
        self.status_code, self.text = code, text


class _Sess:
    def __init__(self, pages):
        self.pages, self.calls, self.headers = pages, [], {}
        import requests
        self.cookies = requests.cookies.RequestsCookieJar()

    def get(self, url, headers=None, timeout=30, allow_redirects=True):
        self.calls.append(url)
        if "/gp/bestsellers" in url or "validateCaptcha" in url:
            self.cookies.set("session-id", "1", domain=".amazon.com")
            return _Resp(200, "<html>ok</html>")
        return _Resp(200, self.pages.pop(0))


def test_amazon_session_follows_continue_button_then_reads(monkeypatch):
    from src.collectors import amazon_session as A
    monkeypatch.setenv("AMAZON_SESSION_FETCH", "1")
    monkeypatch.delenv("ADAPTER_DRY_RUN", raising=False)
    monkeypatch.setattr(A, "GAP", (0, 0))
    monkeypatch.setattr(A.time, "sleep", lambda s: None)
    page = "<html>" + "x" * 60000 + '<span class="a-offscreen">$43.95</span></html>'
    s = _Sess([WALL, page])
    monkeypatch.setattr(A, "_SESS", {"www.amazon.com": s})
    h = A.fetch("https://www.amazon.com/dp/B0C38WV1F6")
    assert h == page
    assert any("validateCaptcha" in u and "amzn=A1" in u for u in s.calls)          # 단추 주소를 한 번 따라감
    assert A.blocked(WALL) and not A.blocked(page)


def test_scraper_falls_back_to_session_only_when_wall(monkeypatch):
    from src.collectors import universal_scraper as U
    from src.collectors import amazon_session as A
    monkeypatch.setenv("AMAZON_SESSION_FETCH", "1")
    monkeypatch.delenv("ADAPTER_DRY_RUN", raising=False)
    monkeypatch.setattr(U, "_DRY_RUN", False, raising=False)

    class R:
        def __init__(self, text):
            self._t, self.apparent_encoding = text.encode(), "utf-8"

        def raise_for_status(self):
            pass

        def iter_content(self, chunk_size=0):
            yield self._t
    import requests
    monkeypatch.setattr(requests, "get", lambda *a, **k: R(WALL))
    monkeypatch.setattr(A, "fetch", lambda url, tries=3: "<html>열림</html>")
    assert U._fetch_html("https://www.amazon.com/dp/B0C38WV1F6") == "<html>열림</html>"
    monkeypatch.setattr(requests, "get", lambda *a, **k: R("<html>보통 가게</html>"))
    assert U._fetch_html("https://shop.example.com/products/a") == "<html>보통 가게</html>"


def test_ssaddr_build_advances_census_inline(state, monkeypatch):
    """운영 11-29: 띄운 집계가 「목록 읽는 중」에 멈춤 — 진단을 부를 때마다 그 자리에서도 잇는다."""
    from src.services import ss_address_audit as A
    from src.utils import bg_job
    monkeypatch.setattr(bg_job, "start", lambda name, fn: (False, {}))              # 서버 스레드가 못 도는 경우
    up = _FakeNaver()
    monkeypatch.setattr(A, "_up", lambda store: up)
    d = A.build("chezgoga", up=up)
    assert d["census"]["state"] == "done" and d["census"]["counts"] == {"SALE": {"11|11": 2}, "SUSPENSION": {"22|22": 2}}
    assert d["verdict"]["suspension"]["src"] == "전수"


def test_url_canon_force_refetch_on_canonical_amazon(monkeypatch):
    from src.services import oneshot_ops as O
    from src.seller_console import collect_history_store as chs
    from src.services import amazon_refetch as AR
    monkeypatch.setattr(chs, "get", lambda iid, **k: {"id": iid, "url": "https://www.amazon.com/dp/B0C38WV1F6", "seller_id": "u1", "extra_json": "{}"})
    calls = []
    monkeypatch.setattr(AR, "run", lambda iid, sids=None, **k: calls.append(iid) or {"ok": True, "saved": True, "after": {"images": 7}})
    iid = "b22f4104" + "0" * 28
    r = O.url_canon(iid)
    assert r["changed"] is False and "refetch" not in r and calls == []             # 기본은 그대로(정본이면 안 돌림)
    r = O.url_canon(iid, force_refetch=True)
    assert calls == [iid] and r["refetch"]["ok"] and r["refetch"]["reason"] == ""
