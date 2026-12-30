"""영어 화면 가드의 씨앗 — 등록한 영어 화면을 **데이터가 든 상태로** 그리기 위한 준비.

빈 계정으로 그리면 표의 줄·상태 배지·버튼 글자가 아예 안 나와서, 거기 남은 한글을 가드가 못 본다.
그래서 영어로 등록한 화면은 여기에 씨앗이 있어야 한다(등록부에 `no_data: True`라고 적은 화면만 빼고).

    def _orders(app, monkeypatch):
        ...저장소에 주문 한 줄을 심는다(제목에 SENTINEL)...
        return {"sentinels": [SENTINEL], "path": "/seller/orders", "admin": False,
                "api_calls": [{"method": "POST", "path": "/seller/orders/sync", "json": {}}]}

    SEEDS["seller_console.orders"] = _orders

돌려주는 표:
  sentinels  심은 사용자 데이터 글자들 — 화면에 **그대로** 남아야 하고(번역·삭제 금지), 한글이어도 번역 누락으로 세지 않는다. 꼭 있어야 한다.
  path       그릴 주소(없으면 등록부의 path, 그것도 없으면 인자 없는 주소).
  admin      관리자 세션으로 그릴지. session = 세션에 더 넣을 값.
  api_calls  오류가 나게 심어 둔 JSON 호출들(없으면 등록부의 apis를 GET으로 부른다).
"""
from __future__ import annotations

SENTINEL = "센티널상품 가나다라"                       # 심어 둔 사용자 데이터 — 번역도 삭제도 되면 안 된다

#: 엔드포인트 → 씨앗 함수(app, monkeypatch) → 위의 표. 화면을 영어로 등록하는 PR이 여기에 한 줄 보탠다.
SEEDS: dict = {}


# ── /seller/markets — 마켓 현황 ──────────────────────────────────────────────
def _uploaded(market, pid, state="", raw="", comment="", price=0, checked="2026-12-20T03:10:00+00:00"):
    review = {"state": state, "status_raw": raw, "comment": comment, "price": price, "checked_at": checked if state else ""}
    return {"market": market, "account": market.partition(":")[2], "product_id": pid, "at": "2026-12-19T01:00:00+00:00",
            "review": review}


#: 쿠팡 반려 사유 원문(마켓이 준 글) — 한 줄 요약(`listing_status.reject_summary`)의 갈래를 전부 지나가게 고른 것.
_REJECT_COMMENTS = ("", "상품명에 금지어가 있습니다", "대표 이미지 규정 위반", "카테고리 불일치", "옵션 단위 오류", "상표권 침해 소지",
                    "표시광고 위반", "KC 인증 정보 누락", "가격 오류", "기타 사유입니다")


def _markets(app, monkeypatch):
    """스토어 줄·합계 띠·상태 뱃지 전부(쿠팡 다섯 · 네이버 아홉 · 그 밖 · 확인 전)·반려 사유 열 갈래·옛 시트 줄 여섯 갈래가 그려진다."""
    from datetime import datetime
    from src.db import market_registrations_pg as ledger
    from src.seller_console import collect_history_store as store
    from src.seller_console import listing_status as LS
    from src.seller_console import market_pick
    from src.seller_console import market_status_sheets as MS
    from src.seller_console import my_listings as ML

    ups = [_uploaded("coupang:gogane", "1001", "approved", price=32000), _uploaded("coupang:gogane", "1002", "pending"),
           _uploaded("coupang:woojoo", "1003", "saved"), _uploaded("coupang:woojoo", "1004", "deleted"),
           _uploaded("coupang", "1005"), _uploaded("elevenst", "3001"), _uploaded("woocommerce", "4001"),
           _uploaded("shopify", "5001")]
    ups += [_uploaded("coupang:gogane", f"11{i:02d}", "rejected", comment=c) for i, c in enumerate(_REJECT_COMMENTS)]
    ups += [_uploaded("smartstore:chezgoga" if i % 2 else "smartstore:gocosmos", f"20{i:02d}", st, raw=raw, price=18000 + i)
            for i, (raw, (st, _word)) in enumerate(LS.NAVER_STATES.items())]
    rows = [{"id": f"seed-{i}", "title": f"{SENTINEL} {i}", "image_url": "", "extra": {"uploaded": [u]}} for i, u in enumerate(ups)]
    monkeypatch.setattr(store, "registered_rows", lambda **_kw: [dict(r) for r in rows])
    monkeypatch.setattr(ledger, "list_rows", lambda **_kw: [])
    monkeypatch.setattr(market_pick, "session_is_shared", lambda *a, **k: True)
    sheet = [MS.MarketStatusItem(marketplace=("coupang", "smartstore", "11st")[i % 3], product_id=f"s{i}", state=st, sku=f"KG-{i}",
                                 title=f"{SENTINEL} S{i}", price=float(19900 + i), currency="KRW", price_krw=19900 + i,
                                 last_synced_at=datetime(2026, 12, 1, 9, 0))
             for i, st in enumerate(("active", "out_of_stock", "error", "price_anomaly", "suspended", "unknown_state"))]

    def fetch_all(self):
        return MS.AllMarketStatus(summaries=[], items=list(sheet), source="sheets")
    monkeypatch.setattr(MS.MarketStatusSheetsAdapter, "fetch_all", fetch_all)

    # 「상태 확인」이 만나는 실패 일곱 갈래 + 성공 한 건 — 한 번에 묻는 여덟 줄이 차례로 받는다
    answers = [{"error": "IP_NOT_ALLOWED"}, {"error": "자격증명 미설정"}, {"error": "HTTP 401"}, {"error": "HTTP 404"},
               {"error": "timeout"}, {"error": "알 수 없는 응답"}, {"state": "reviewing"},
               {"state": "approved", "price": 32000, "checked_at": "2026-12-23T01:00:00+00:00"}]
    monkeypatch.setattr(ML, "_rec_of", lambda r, _ids: {"market": r["market"], "product_id": r["product_id"]})
    monkeypatch.setattr(ML, "_save", lambda *_a, **_k: True)
    monkeypatch.setattr(LS, "query_many", lambda recs: [dict(answers[i % len(answers)]) for i, _r in enumerate(recs)])
    post = {"method": "POST", "headers": {"Referer": "/seller/markets"}}
    return {"sentinels": [SENTINEL], "path": "/seller/markets", "admin": True, "api_calls": [
        dict(post, path="/seller/markets/sync", json={"marketplace": "all"}),
        dict(post, path="/seller/markets/integration-diagnostics", json={}),
        dict(post, path="/seller/markets/integration-diagnostics", json={"market": "no-such-market"}),
    ]}


SEEDS["seller_console.markets_overview"] = _markets


# ── /seller/settings — 기본 등록 마켓 ────────────────────────────────────────
def _market_settings(app, monkeypatch):
    """마켓 줄(연결 안 된 줄 포함)·위험 검사 후보와 허용한 이름(사용자가 고른 낱말 = 사용자 데이터)이 그려진다."""
    from src.services import risk_gate
    monkeypatch.setattr(risk_gate, "allow_candidates", lambda: [{"key": "k1", "label": f"{SENTINEL} A", "count": 3},
                                                                {"key": "k2", "label": f"{SENTINEL} B", "count": 1}])
    monkeypatch.setattr(risk_gate, "allowlist", lambda: {f"{SENTINEL} C"})
    return {"sentinels": [SENTINEL], "path": "/seller/settings", "admin": True, "api_calls": [
        {"method": "POST", "path": "/seller/settings/risk-allow", "json": {"label": ""}, "headers": {"Referer": "/seller/settings"}},
    ]}


SEEDS["seller_console.settings_markets"] = _market_settings


# ── /seller/markets/connect(+/<market>) — 마켓 연결 ──────────────────────────
def _connect_statuses(real):
    """실제 상태표(칸 이름·도움말·구역 이름은 진짜 그대로)에 값만 채운다 — 저장된 키·서버 키·미리 채운 값·빈 칸이 다 그려지게."""
    out = []
    for st in real:
        st = dict(st, fields=[dict(f) for f in st["fields"]])
        if st["market"] == "coupang":
            st.update(connected=True, has_seller_credentials=True)
            for f in st["fields"]:
                f.update(has_value=True, display="A0123" if not f.get("secret") else "ab••••yz")
                if f["env"] == "COUPANG_SECRET_KEY":
                    f.update(from_global=True, display="(고가브릿지에 저장된 값)")
                if f["env"] in ("COUPANG_RETURN_ADDRESS", "COUPANG_RETURN_ADDRESS_DETAIL", "COUPANG_RETURN_CHARGE_NAME"):
                    f.update(display=SENTINEL)                      # 사람이 넣은 한국어 주소·이름
                if f["env"] == "COUPANG_RETURN_CHARGE":
                    f.update(has_value=False, display="", suggest="5000")
        out.append(st)
    return out


def _connect(path):
    def seed(app, monkeypatch):
        """마켓 다섯(쿠팡은 키 저장됨 · 나머지는 키 필요)·쿠팡 계정 카드 둘·네이버 A/S 줄 셋·허용 IP 두 갈래·드로어의 칸 전부가 그려진다."""
        import io
        from src.seller_console import market_credentials as mc
        from src.seller_console import views
        from src.uploaders import naver_as
        real_all, real_one = mc.all_status, mc.status
        monkeypatch.setattr(mc, "all_status", lambda seller: _connect_statuses(real_all(seller)))
        monkeypatch.setattr(mc, "status", lambda seller, market: _connect_statuses([real_one(seller, market)])[0])
        labels = {f["env"]: f["label"] for f in mc.MARKET_CRED_FIELDS["coupang"]}

        def card(acct, label, ready, note, source):
            vals = {"COUPANG_VENDOR_USER_ID": "wing-id", "COUPANG_OUTBOUND_SHIPPING_PLACE_CODE": "",
                    "COUPANG_OVERSEAS_OUTBOUND_SHIPPING_PLACE_CODE": "2222", "COUPANG_RETURN_CENTER_CODE": "3333",
                    "COUPANG_RETURN_ADDRESS": SENTINEL}
            return {"account": acct, "label": label, "vendor_id": "A00000000", "ready": ready, "note": note,
                    "fields": [{"env": e, "label": labels[e], "value": v, "source": source if v else ""} for e, v in vals.items()]}
        monkeypatch.setattr(views, "_coupang_account_cards", lambda seller: [
            card("gogane", "고가네", True, "", "저장값"), card("woojoo", "우주대행", False, "키 확인", "서버 환경변수 X")])
        rows = [{"account": "chezgoga", "label": "셰고가", "value": "010-1111-2222", "source": "설정"},
                {"account": "gocosmos", "label": "고코스모스", "value": "02-333-4444", "source": "서버 기본값"},
                {"account": naver_as.DEFAULT, "label": "내 스토어", "value": "", "source": "없음"}]
        monkeypatch.setattr(views, "_naver_as_rows", lambda: [dict(r) for r in rows])
        monkeypatch.setattr(views, "_allowlist_ips", lambda: {
            "coupang": {"ips": ["203.0.113.7"], "complete": True},
            "elevenst": {"ips": ["198.51.100.1", "198.51.100.2"], "complete": False}})
        real_save = naver_as.save

        def as_save(values, **kw):                                   # 형식 검사는 진짜 그대로, 저장소에는 쓰지 않는다
            for v in values.values():
                naver_as.normalize(v)
        monkeypatch.setattr(naver_as, "save", as_save)
        assert real_save is not as_save
        # 쿠팡이 불러오기를 거부하는 자리 — 업로더는 진짜 그대로 돌고, 바깥 호출(`relay_request`)만 401·403·500으로 답한다.
        #   감싼 말(「쿠팡 인증 실패 — …」)은 우리가 쓴 것이라 영어로 나가야 한다(쿠팡 본문은 영어 원문 그대로).
        from src.pipeline import coupang_replicate as cr
        from src.seller_console import coupang_shipping_lookup as lookup
        from src.uploaders import coupang_uploader as cu
        # 계정 키 이름·끝 4자·길이(401 문장 끝에 붙는다) — 모양은 `coupang_key_source`가 실제로 주는 그대로.
        monkeypatch.setattr(cr, "coupang_key_source", lambda acct: {
            "access_env": "COUPANG_WOOJOO_ACCESS_KEY", "access_tail": "…0001 (20자)",
            "secret_env": "COUPANG_WOOJOO_SECRET_KEY", "secret_len": 11})

        class _Answer:
            headers = {"Content-Type": "application/json"}

            def __init__(self, status, body):
                self.status_code, self.text, self.content = status, body, body.encode()

            def json(self):
                import json
                return json.loads(self.text)

            def raise_for_status(self):
                return None

        def refuse(method, url, **kw):
            woojoo = str(kw.get("key") or "") == "A00012345" and "fake-access-key-0001" in str(kw.get("headers"))
            if "returnShippingCenters" in url:
                return _Answer(401, '{"code":"ERROR","message":"Specified signature is expired."}')
            return _Answer(403 if woojoo else 500, '{"code":"ERROR","message":"Your ip address is not allowed."}')
        monkeypatch.setattr(cu, "relay_request", refuse)
        real_uploader = lookup._uploader
        fakes = {"": dict(access_key="fake-access-key-0002", secret_key="fake-secret", vendor_id="A00099999"),
                 "woojoo": dict(access_key="fake-access-key-0001", secret_key="fake-secret", vendor_id="A00012345", account="woojoo")}
        monkeypatch.setattr(lookup, "_uploader",
                            lambda acct: cu.CoupangUploader(**fakes[acct]) if acct in fakes else real_uploader(acct))
        # 저장소가 내려간 자리 — 형식이 맞는 값을 보내면 저장소 상태 문장(진짜 그대로)이 사유로 올라온다.
        real_state = mc.backend_state()
        monkeypatch.setattr(mc, "backend_state", lambda: {
            "backend": "file", "degraded": True,
            "reason": "DB(Postgres)에 연결하지 못했습니다 — 지금 저장하면 재시작 때 사라지고 다른 워커에는 보이지 않습니다"})
        assert "degraded" in real_state
        # 파일 올리기 — 바깥 저장소로 나가지 않게 자격을 비운다(「자격 미설정」 사유가 그대로 올라온다).
        for name in ("CLOUDINARY_CLOUD_NAME", "CLOUDINARY_API_KEY", "CLOUDINARY_API_SECRET", "CLOUDINARY_URL"):
            monkeypatch.delenv(name, raising=False)
        post = {"method": "POST", "headers": {"Referer": path}}
        one = "/seller/markets/connect/coupang"
        return {"sentinels": [SENTINEL], "path": path, "admin": True, "api_calls": [
            dict(post, path=one, json={"values": "글자"}),                                   # values 형식
            dict(post, path=one, json={"values": {"NOT_A_FIELD": "1"}}),                    # 이 마켓에 없는 칸
            dict(post, path=one, json={"values": {"COUPANG_VENDOR_ID": "  "}}),             # 모두 빈 값
            dict(post, path="/seller/markets/naver-as", json={"values": {}}),               # 저장할 스토어 없음
            dict(post, path="/seller/markets/naver-as", json={"values": {"chezgoga": "abc", naver_as.DEFAULT: "abc"}}),
            dict(post, path="/seller/markets/naver-as", json={"values": {"chezgoga": "", naver_as.DEFAULT: ""}}),  # 저장 → 줄·문장
            dict(post, path="/seller/markets/connect/coupang/invoice", json={}),            # 파일 없음
            dict(post, path="/seller/markets/connect/coupang/invoice", data={"file": (io.BytesIO(b""), "a.pdf")},
                 content_type="multipart/form-data"),                                       # 빈 파일
            dict(post, path="/seller/markets/connect/coupang/invoice", data={"file": (io.BytesIO(b"plain text"), "a.pdf")},
                 content_type="multipart/form-data"),                                       # 형식 아님
            dict(post, path="/seller/markets/connect/coupang/lookup", json={"expected_client_id": "A00099999"}),             # 쿠팡 401(반품지) · 500(출고지)
            dict(post, path="/seller/markets/connect/coupang/woojoo/lookup", json={}),      # 계정 키 — 401(키 이름 붙음) · 403
            dict(post, path="/seller/markets/connect/coupang/gogane/lookup", json={}),      # 키 없음
            dict(post, path="/seller/markets/connect/shopify", json={"values": {"SHOPIFY_SHOP": "demo.myshopify.com"}}),  # 저장소 내려감
            dict(post, path="/seller/markets/connect/coupang/woojoo/profile",
                 json={"values": {"COUPANG_RETURN_CENTER_CODE": "3333"}}),                  # 저장소 내려감(계정 프로필)
            dict(post, path="/seller/markets/connect/coupang/invoice", data={"file": (io.BytesIO(b"%PDF-1.4 demo"), "a.pdf")},
                 content_type="multipart/form-data"),                                       # 올리기 실패(저장소 자격 없음)
            dict(post, path="/seller/markets/connect/coupang/gogane/profile", json={"values": {"NOT_SHIPPING": "1"}}),
            dict(post, path="/seller/markets/connect/coupang/gogane/profile", json={"values": {}}),
        ]}
    return seed


SEEDS["seller_console.markets_connect"] = _connect("/seller/markets/connect")
SEEDS["seller_console.markets_connect_one"] = _connect("/seller/markets/connect/coupang")


# ── /seller/settlement — 장부 · 정산 ─────────────────────────────────────────
def settlement_orders():
    """빠진 이유의 갈래 전부 + 계산한 줄 넷(직접 적은 원가 · 내역 있는 원가 · 손실 · 모르는 마켓) + 합계에서 뺀 취소 한 건."""
    def order(oid, status="paid", total="50000", landed=None, items=None, market="coupang"):
        d = {"order_id": oid, "marketplace": market, "status": status, "total_krw": total, "shipping_fee_krw": "0",
             "landed_cost_krw": landed, "items": [{"sku": "NOLINK", "qty": 1, "title": SENTINEL}] if items is None else items}
        return type("SeedOrder", (), {"to_dict": lambda self: dict(d)})()

    def item(sku, qty=1, **opts):
        return {"sku": sku, "qty": qty, "title": SENTINEL, "options": opts}
    return [
        order(f"{SENTINEL} 1", landed="30000"),                                    # 계산한 줄 — 직접 적은 원가
        order("DONE-2", items=[item("KNOWN")], market="smartstore"),               # 원가 내역(상품값 · 해외배송비 · 관부가세)
        order("LOSS-1", total="20000", landed="30000", market="11st"),             # 손실
        order("DONE-4", landed="10000", market="woocommerce"),
        order("DONE-5", landed="10000", market="shopify"),
        order("DONE-6", landed="10000", market=""),                                # 마켓을 모르는 주문 — 「미입력」
        order("NOCOST-1"),                                                         # 원가 없음
        order("KRW-1", items=[item("DOMESTIC")]),                                  # 국내 가게 상품
        order("NOFX-1", items=[item("NOFX")]),                                     # 환율 없음
        order("QTY-1", items=[item("KNOWN", qty=0)]),                              # 수량 확인
        order("EMPTY-1", items=[]),                                                # 상품 정보 없음
        order("SOME-1", items=[item("KNOWN"), item("NOLINK"), item("NOFX")]),      # 상품 3개 중 2개 — …
        order("NOSALE-1", total="0", items=[item("KNOWN")]),                       # 판매가 모름
        order("PART-1", landed="30000", items=[item("KNOWN", cancel_count=1)]),    # 일부 취소
        order("HOLD-1", status="split_hold", landed="30000"),                      # 확인 보류 둘
        order("HOLD-2", status="account_hold", landed="30000"),
        order("GONE-1", status="canceled", landed="30000"),                        # 취소 — 합계에서 뺀 줄(목록에는 없다)
    ]


def settlement_find(_market, item):
    sku = (item or {}).get("sku")
    if sku == "KNOWN":
        return {"buy_price": 20, "buy_currency": "USD", "ship_krw": 9000, "duty_krw": None, "source": "수집 상품"}
    if sku == "DOMESTIC":
        return {"buy_price": 15000, "buy_currency": "KRW"}
    if sku == "NOFX":
        return {"buy_price": 20, "buy_currency": "XQZ"}
    return {}


def patch_settlement(monkeypatch, orders):
    from src.seller_console import net_profit
    from src.seller_console.orders import sync_service
    monkeypatch.setenv("FX_USE_LIVE", "0")
    monkeypatch.setattr(net_profit, "_default_find", lambda: settlement_find)
    monkeypatch.setattr(sync_service.OrderSyncService, "list_orders", lambda self, filters=None, limit=50, offset=0: list(orders))


def _settlement(app, monkeypatch):
    patch_settlement(monkeypatch, settlement_orders())
    return {"sentinels": [SENTINEL], "path": "/seller/settlement?month=2026-12"}


SEEDS["seller_console.settlement_report"] = _settlement


# ── /seller/dashboard · /seller/ — 첫 화면 ───────────────────────────────────
#: 마켓이 준 등록 보류 사유 원문(틀에 끼는 값 — 영어 화면에서도 한국어로 남아 `lang="ko"` 섬이 된다).
DASHBOARD_HOLD_REASON = "판매자 귀책 사유로 보류되었습니다"


def dashboard_rows(now=None):
    """대시보드가 읽는 상품 줄(`collect_history_store.dashboard_rows` 모양) — 줄을 만드는 코드는 진짜 그대로 돈다.

    손댈 것 일곱 갈래(반려 둘 · 보내기 실패 둘 · 수집 실패 둘 · 수집기 안 돎 · 지우기 제안 · 등록 보류 둘 · 확인 필요),
    돌아가는 것(재수집 대기), 최근 동작(수집 · 등록 · 보냄/실패 · 다듬기 · 상태 조회)이 다 나오게 고른 것."""
    from datetime import datetime, timedelta, timezone
    now = now or datetime.now(timezone.utc)

    def ago(**kw):
        return (now - timedelta(**kw)).isoformat()

    def up(market, state="approved", raw="", **more):
        return dict({"market": market, "account": market.partition(":")[2], "product_id": "9" + str(abs(hash(market)) % 1000),
                     "at": ago(hours=30), "review": {"state": state, "status_raw": raw, "checked_at": ago(minutes=50)}}, **more)
    extras = [
        {"uploaded": [up("coupang:gogane", "rejected")]},
        {"uploaded": [up("smartstore:chezgoga", "rejected", "PROHIBITION")]},
        {"uploaded": [up("coupang:woojoo")], "coupang_detail_sync": {"coupang:woojoo": {"ok": False, "at": ago(hours=2)}}},
        {"uploaded": [up("smartstore:gocosmos", "approved", "SALE", detail_sync={"ok": False, "at": ago(hours=3)})]},
        {"attn": {"fail": "수집 실패 · 3회 시도 후 멈춤 · 자동 재수집 3회를 다 썼어요 — 「원본에서 다시 수집」"}},
        {"attn": {"fail": "수집 실패 · 가격·갤러리를 못 읽었어요 · 자동 재수집이 없어요 — 「원본에서 다시 수집」"}},
        {"attn": {"refetch": True, "refetch_since": ago(days=9)}},
        {"attn": {"erase": 2, "check": [f"{SENTINEL} 상표"]}},
        {"risk_skip": {"reason": "서버가 받지 못했어요"}},
        {"risk_skip": {"reason": DASHBOARD_HOLD_REASON}},
        {"attn": {"refetch": True, "refetch_since": ago(days=2)}},
        {"uploaded": [up("coupang:gogane"), up("smartstore:chezgoga", "pending", "UNADMISSION"), up("elevenst", ""),
                      up("smartstore:gocosmos", "approved", "SALE", detail_sync={"ok": True, "at": ago(hours=4)})],
         "coupang_detail_sync": {"coupang:gogane": {"ok": True, "at": ago(hours=5)}},
         "_polish_ats": [ago(hours=6), ago(hours=6, minutes=1)]},
    ]
    return [{"id": f"dash-{i}", "title": f"{SENTINEL} {i}", "extra": ex, "attn_n": 0 if i >= 10 else 1,
             "collected_at": ago(days=1, minutes=i), "last_action_at": ago(hours=i + 1)} for i, ex in enumerate(extras)]


def _dashboard(path):
    def seed(app, monkeypatch):
        """오늘 할 일(종류마다) · 돌아가는 것 네 줄 + PC 수집기 + 틱 · 최근 동작 · 마켓 카드 넷 · 관리자의 「오늘 누를 것」이 그려진다.

        줄을 만드는 코드(`attention` · `home_bundles` · `ext_heartbeat` · `tick_watch` · `today_card`)는 진짜 그대로 돌고,
        그 아래 저장소 읽기만 심은 값으로 바꾼다(DB · 마켓 · 바깥 호출 없음)."""
        from datetime import datetime, timedelta, timezone
        from src.db import image_translate_queue_pg as q
        from src.pipeline import ops_snapshot
        from src.pipeline import reject_watch
        from src.seller_console import home_bundles as HB
        from src.seller_console import market_pick
        from src.services import coupang_detail_refresh as cdr
        from src.services import ext_heartbeat as hb
        from src.services import naver_detail_refresh as ndr
        from src.services import tick_watch as tw
        from src.services import today_card as tc
        now = datetime.now(timezone.utc)
        rows = dashboard_rows(now)
        monkeypatch.setattr(HB, "_rows", lambda _ids: [dict(r) for r in rows])
        monkeypatch.setattr(market_pick, "session_is_shared", lambda *a, **k: True)
        words = [k["ko"] if isinstance(k, dict) else str(k) for k in
                 (reject_watch.REJECTION_KINDS.values() if isinstance(reject_watch.REJECTION_KINDS, dict) else reject_watch.REJECTION_KINDS)]
        monkeypatch.setattr(HB, "_ledger_rejections", lambda limit=50, seller_ids=None: [
            {"account": ("gogane", "woojoo")[i % 2], "title": f"{SENTINEL} L{i}", "product_id": str(7000 + i), "kind_word": w,
             "checked_at": (now - timedelta(days=i * 3)).isoformat() if i else ""} for i, w in enumerate(words)])
        monkeypatch.setattr(cdr, "queue_rows", lambda *a, **k: [{}])
        monkeypatch.setattr(ndr, "queue_rows", lambda *a, **k: [{}, {}])
        monkeypatch.setattr(q, "counts", lambda *a, **k: {"queued": 1, "running": 0})
        monkeypatch.setattr(q, "day_count", lambda *a, **k: 4)
        monkeypatch.setattr(ops_snapshot, "account_tiles", lambda: [
            {"market": "coupang", "account": "gogane", "connected": True}, {"market": "coupang", "account": "woojoo", "connected": False},
            {"market": "smartstore", "account": "chezgoga", "connected": True}])

        class _Beat:                                                 # PC 수집기 신호: 3시간 전에 끊김(버전 있음)
            def state_get(self, _key):
                return {"at": (now - timedelta(hours=3, minutes=5)).isoformat(), "version": "1.5.160"}
        monkeypatch.setattr(hb, "_st", lambda: _Beat())
        real_tick = tw.status
        monkeypatch.setattr(tw, "status", lambda *a, **k: real_tick(leases=[], runs={"web": {tw.TICK: {"last_at": (now - timedelta(minutes=95)).isoformat()}}}))
        saved = {"chezgoga": {"at": (now - timedelta(minutes=7)).isoformat(), "todo_n": 3, "now_n": 2, "first": "품절 처리"},
                 "gocosmos": {"at": (now - timedelta(hours=30)).isoformat(), "todo_n": 1, "now_n": 1, "first": "판매 재개"}}
        monkeypatch.setattr(tc, "get", lambda store: dict(saved.get(store) or {}))
        monkeypatch.setattr(tc, "refresh_async", lambda *a, **k: None)
        monkeypatch.setattr(tc, "refreshing", lambda *a, **k: [])
        call = {"headers": {"Referer": path}}
        return {"sentinels": [SENTINEL], "path": path, "admin": True, "api_calls": [
            dict(call, method="GET", path="/seller/admin/today-cards.json"),
            dict(call, method="POST", path="/seller/collect/no-such-item/recollect", json={"mode": "queue"}),
            dict(call, method="POST", path="/seller/collect/no-such-item/discard", json={}),
        ]}
    return seed


SEEDS["seller_console.dashboard"] = _dashboard("/seller/dashboard")
SEEDS["seller_console.index"] = _dashboard("/seller/")


# ── /seller/m — 폰 홈(수집 칸 + 더보기 칸) ───────────────────────────────────
#: 공유로 받은 줄이 담기지 못한 사유(저장된 한국어) — 아는 문장 둘과, 사유가 비어 있을 때의 기본 문장.
MOBILE_SHARE_ERRORS = ("담는 중 서버 오류가 났어요 — 다시 공유해 주세요.", "세 번 시도했지만 담지 못했어요 — 다시 공유해 주세요.", "")


def mobile_recent_rows():
    """폰 홈 「최근 수집」이 읽는 줄(`collect_history_store.list_items(lean=True)` 모양) — 사진 있는 줄 · 없는 줄 · 제목 없는 줄."""
    return [
        {"id": "m-1", "title": f"{SENTINEL} 1", "price": "12.50", "currency": "USD", "domain": "shop.example",
         "image_url": "https://img.example/a.jpg", "extra_json": "{}"},
        {"id": "m-2", "title": f"{SENTINEL} 2", "price": "", "currency": "", "domain": "store.example", "image_url": "", "extra_json": "{}"},
        {"id": "m-3", "title": "", "price": "3000", "currency": "JPY", "domain": "mall.example", "image_url": "", "extra_json": "not json"},
    ]


def _mobile_home(app, monkeypatch):
    """최근 수집 세 줄(제목 없는 줄 포함) · 더보기의 메뉴 · 계정 칸(로그인 세션)이 그려지고, 이 화면이 부르는 JSON이 사유를 돌려준다.

    줄을 만드는 코드(`_mobile_recent` · `_quick_collect` · `collect_share_inbox`)는 진짜 그대로 돈다 — 그 아래 저장소 읽기 ·
    페이지 읽기(바깥 호출)만 심은 값으로 바꾼다. 한도는 「이번 달 수집 30개를 다 쓴 Free 계정」으로 심는다."""
    from src.seller_console import collect_history_store as store
    from src.seller_console import usage_meter
    from src.seller_console import views
    from src.services import share_inbox as SI
    monkeypatch.setattr(store, "list_items", lambda *a, **k: mobile_recent_rows())
    monkeypatch.setattr(store, "find_by_product_key", lambda url, **k: {"id": "m-1"} if "dup" in url else None)
    monkeypatch.setattr(views, "_collect_real_draft", lambda url, **k: {"title": "x", "images": []} if ("full" in url or "dup" in url) else None)

    def _limit(*a, **k):
        raise usage_meter.UsageLimitReached("collect", 30, 30, "free")
    monkeypatch.setattr(store, "append", _limit)
    monkeypatch.setattr(SI, "for_user", lambda _ids: {
        "pending": [{"id": "p1", "host": "shop.example", "at": "2026-12-24T01:00:00+00:00"}],
        "failed": [{"id": f"f{i}", "host": "shop.example", "error": e or "담지 못했어요", "at": "2026-12-24T00:00:00+00:00"}
                   for i, e in enumerate(MOBILE_SHARE_ERRORS)],
        "recent_done": 0})
    monkeypatch.setattr(SI, "dismiss", lambda *a, **k: False)
    path = "/seller/m"
    call = {"headers": {"Referer": path}, "method": "GET"}
    return {"sentinels": [SENTINEL], "path": path, "session": {"user_id": "u1", "user_email": "demo@goga.kr"}, "api_calls": [
        dict(call, path="/seller/collect/quick?fmt=json&u=not-a-link"),
        dict(call, path="/seller/collect/quick?fmt=json&u=https%3A%2F%2Fshop.example%2Fp%2F1"),
        dict(call, path="/seller/collect/quick?fmt=json&u=https%3A%2F%2Fshop.example%2Fdup%2F1"),
        dict(call, path="/seller/collect/quick?fmt=json&u=https%3A%2F%2Fshop.example%2Ffull%2F1"),
        dict(call, path="/seller/collect/share/inbox.json"),
        dict(call, method="POST", path="/seller/collect/share/inbox/no-such-row/dismiss"),
    ]}


SEEDS["seller_console.mobile_home"] = _mobile_home


# ── /seller/collect — 상품 수집(3단계) ───────────────────────────────────────
def collect_state_row():
    """`/seller/collect/<id>/state`가 읽는 초안 한 줄 — 제목만 있고 가격·사진은 아직 없다."""
    return {"id": "c-1", "seller_id": "u1", "title": f"{SENTINEL} 1", "url": "https://shop.example/p/1",
            "extra_json": '{"title": "x", "uncollected": ["price", "images"]}'}


def _collect(app, monkeypatch):
    """내 소싱처 칩(셀러가 지은 이름 = 데이터)이 그려지고, 이 화면이 부르는 JSON 일곱 갈래가 사유를 돌려준다.

    문장을 만드는 코드(`collect_preview` · `collect_bulk` · `collect_input` · `preview_fail_message` · `collect_save` ·
    `collect_localize` · `collect_upload` · `collect_item_state`)는 진짜 그대로 돈다 — 그 아래 페이지 읽기 · 아마존 확인 ·
    저장소(바깥 호출)만 심은 값으로 바꾼다. 바깥으로 나가는 호출은 하나도 없다."""
    from src.api import extension_api
    from src.collectors import amazon_check
    from src.seller_console import collect_history_store as store
    from src.seller_console import my_sources_store
    from src.seller_console import usage_meter
    from src.seller_console import views

    def _draft(url, **_k):
        if "boom" in url:
            raise RuntimeError("stubbed fetch error")
        if "full" in url or "limit" in url:
            return {"title": f"{SENTINEL} 1", "title_ko": f"{SENTINEL} 1", "images": ["https://img.example/a.jpg"],
                    "price": "12.50", "currency": "USD", "source": "jsonld", "warnings": []}
        return None
    monkeypatch.setattr(views, "_collect_real_draft", _draft)

    def _one(url, **_k):
        """일괄 수집의 한 건 — 페이지를 읽으러 나가는 자리. 사유 문장은 진짜 함수(`fail_message`)가 만든다."""
        from src.collectors.fail_reason import fail_message
        if "full" in url:
            return {"url": url, "ok": True, "item_id": "c-1", "title": f"{SENTINEL} 1"}
        if "notitle" in url:
            return {"url": url, "ok": True, "item_id": "c-2", "title": ""}
        if "persist" in url:
            return {"url": url, "ok": False, "error": "저장 영속화 실패(재시도 필요)"}
        return {"url": url, "ok": False, "error": fail_message(url)}
    monkeypatch.setattr(extension_api, "collect_one_url", _one)
    monkeypatch.setattr(amazon_check, "check", lambda url, **_k: {"state": "not_found", "asin": "B000000000"})
    monkeypatch.setattr(my_sources_store, "list_sources_view", lambda *a, **k: [
        {"label": SENTINEL, "domain": "shop.example"}])
    monkeypatch.setattr(store, "list_items", lambda *a, **k: [])
    monkeypatch.setattr(store, "find_by_product_key", lambda url, **k: {"id": "c-1", "title": f"{SENTINEL} 1"} if "dup" in url else None)
    monkeypatch.setattr(store, "get", lambda item_id, **k: collect_state_row() if item_id == "c-1" else None)
    monkeypatch.setattr(store, "update", lambda *a, **k: True)

    def _append(*a, **k):
        if "limit" in str(k.get("url") or ""):
            raise usage_meter.UsageLimitReached("collect", 30, 30, "free")
        return "c-1"
    monkeypatch.setattr(store, "append", _append)
    path = "/seller/collect"
    post = {"headers": {"Referer": path}, "method": "POST"}
    get = {"headers": {"Referer": path}, "method": "GET"}
    shop = "https://shop.example"
    return {"sentinels": [SENTINEL], "path": path, "session": {"user_id": "u1", "user_email": "demo@goga.kr"}, "api_calls": [
        dict(post, path="/seller/collect/preview", json={}),                                     # 빈 칸
        dict(post, path="/seller/collect/preview", json={"url": f"{shop}/full/1"}),              # 가져온 미리보기
        dict(post, path="/seller/collect/preview", json={"url": f"{shop}/full/1", "save": True}),
        dict(post, path="/seller/collect/preview", json={"url": f"{shop}/limit/1", "save": True}),   # 이번 달 한도
        dict(post, path="/seller/collect/preview", json={"url": f"{shop}/blocked/1"}),           # 못 읽은 소싱처
        dict(post, path="/seller/collect/preview", json={"url": "https://www.temu.com/g-1.html"}),   # 서버가 못 읽는 사이트
        dict(post, path="/seller/collect/preview", json={"url": f"{shop}/boom/1"}),              # 읽다가 오류
        dict(post, path="/seller/collect/preview", json={"url": "https://item.taobao.com/item.htm?id=1"}),
        dict(post, path="/seller/collect/bulk", json={"urls": ""}),
        dict(post, path="/seller/collect/bulk", json={"urls": [
            f"{shop}/full/1", f"{shop}/notitle/1", f"{shop}/blocked/1", f"{shop}/persist/1", "https://www.temu.com/g-1.html",
            "not a link", "https://www.amazon.com/dp/B000000000"]}),
        dict(post, path="/seller/collect/localize", json={}),
        dict(post, path="/seller/collect/localize", json={"product": {"title": "x"}}),
        dict(post, path="/seller/collect/localize", json={"product": {"title": "x"}, "target_locales": ["en-US"]}),
        dict(post, path="/seller/collect/save", json={}),
        dict(post, path="/seller/collect/save", json={"title": "x", "price": "abc", "currency": "USD"}),
        dict(post, path="/seller/collect/save", json={"title": "x", "price": "12", "currency": ""}),
        dict(post, path="/seller/collect/upload", json={}),
        dict(post, path="/seller/collect/upload", json={"product": {"title": "x"}, "markets": []}),
        dict(get, path="/seller/collect/upload/job/no-such-job"),
        dict(get, path="/seller/collect/no-such-row/state"),
        dict(get, path="/seller/collect/c-1/state"),
    ]}


SEEDS["seller_console.collect"] = _collect


# ── 북마클릿 받는 화면 · 북마클릿 수집 결과(3단계) ────────────────────────────
URL_SENTINEL = "센티널주소"                              # 주소에 든 한글 — 상품 주소는 데이터다(옮기지 않는다)


def stub_collect_entry(monkeypatch):
    """북마클릿 두 화면이 닿는 바깥 자리(페이지 읽기 · 번역 · 저장소 · 발굴 후보 등록)를 심은 값으로 바꾼다 — 바깥 호출 0.

    주소의 낱말로 갈래를 고른다: `full` 읽힘 · `dup` 이미 수집함 · `limit` 이번 달 한도 · `broken` 저장 실패 · 그 밖 = 못 읽음."""
    from src.seller_console import collect_history_store as store
    from src.seller_console import usage_meter
    from src.seller_console import views

    def _draft(url, **_k):
        if any(w in url for w in ("full", "limit", "broken", "dup")):
            return {"title": f"{SENTINEL} 1", "title_ko": f"{SENTINEL} 1", "images": ["https://img.example/a.jpg"],
                    "price": "12.50", "currency": "USD", "source": "jsonld", "warnings": []}
        return None

    def _append(*_a, **k):
        url = str(k.get("url") or "")
        if "limit" in url:
            raise usage_meter.UsageLimitReached("collect", 30, 30, "free")
        if "broken" in url:
            raise RuntimeError("stubbed store error")
        return "c-1"
    monkeypatch.setattr(views, "_collect_real_draft", _draft)
    monkeypatch.setattr(views, "_translate_draft", lambda draft: draft)
    monkeypatch.setattr(views, "_register_discovery_candidate_from_collection", lambda *a, **k: None)
    monkeypatch.setattr(store, "append", _append)
    monkeypatch.setattr(store, "find_by_product_key", lambda url, **k: {"id": "c-1"} if "dup" in url else None)


def _collect_receiver(app, monkeypatch):
    """받는 화면에는 서버가 그리는 데이터가 없다(no_data — 상태는 전부 스크립트가 그린다). 저장 주소의 사유 다섯 갈래만 잰다."""
    stub_collect_entry(monkeypatch)
    path = "/seller/collect/receiver"
    post = {"method": "POST", "path": "/seller/collect/receive", "headers": {"Referer": path}}
    shop = "https://shop.example"
    return {"sentinels": [], "path": path, "api_calls": [
        dict(post, json={}),                                                        # 주소가 없다
        dict(post, json={"url": f"{shop}/p/1"}),                                    # 제목도 사진도 못 읽음
        dict(post, json={"url": f"{shop}/limit/1", "title": "x"}),                  # 이번 달 한도
        dict(post, json={"url": f"{shop}/broken/1", "title": "x"}),                 # 저장 실패
        dict(post, json={"url": f"{shop}/full/1", "title": "x", "images": [f"{shop}/a.jpg"]}),   # 수집됨
    ]}


SEEDS["seller_console.collect_receiver"] = _collect_receiver


def _collect_quick(app, monkeypatch):
    """못 읽은 페이지의 결과 화면 — 사유 한 줄 · 한글이 든 상품 주소(데이터) · 단추 셋 · 확장 안내가 그려진다."""
    stub_collect_entry(monkeypatch)
    return {"sentinels": [URL_SENTINEL], "path": f"/seller/collect/quick?u=https://shop.example/p/{URL_SENTINEL}"}


SEEDS["seller_console.collect_quick"] = _collect_quick


# ── 로그인(3단계) ────────────────────────────────────────────────────────────
def _login(app, monkeypatch):
    """로그인 화면에는 데이터로 그려지는 자리가 없다(no_data) — 패스키 단추가 부르는 JSON 둘의 실패 사유만 잰다.

    기기도 패스키 서버도 없이 부른다: 옵션은 모듈이 없으면 503 사유, 있으면 옵션(사람용 글자 없음). 확인은 세션에 시도가 없어 400 사유."""
    return {"sentinels": [], "path": "/auth/login", "api_calls": [
        {"method": "POST", "path": "/auth/passkey/login/verify", "json": {}},
        {"method": "POST", "path": "/auth/passkey/login/options", "json": {}},
        {"method": "POST", "path": "/auth/passkey/login/verify", "json": {"credential": {"id": "no-such-credential"}}},
    ]}


SEEDS["auth.login"] = _login


# ── 내 작업공간 · 요금제 · 계정 삭제 · 연결 키 · 알림 설정 ─────────────────────────
class _MeUser:
    """가입 기록이 있는 사람 — 이름에 심어 둔 데이터가 들어 있고(첫 글자는 로마자 — 아바타 한 글자), 카카오만 연결, 이메일 미인증(배지 · 날짜 · 로그인 연결 줄이 다 그려진다)."""
    name, email, email_verified, role, avatar_url = "Kim " + SENTINEL, "me@example.com", False, "seller", ""
    created_at, last_login_at = "2026-11-02T01:00:00+00:00", "2026-12-29T01:00:00+00:00"
    social_accounts = [type("S", (), {"provider": "kakao"})()]


def _my_page(app, monkeypatch):
    """서류 둘(유효 · 만료 — 발급 기관은 사람이 넣은 값)과 가입 기록을 심는다. JSON은 서류 추가 · 삭제 · 고급 기능 저장의 실패 사유."""
    from src.auth import user_store
    from src.seller_console import advanced_gate, user_docs
    monkeypatch.setattr(user_store, "get_store", lambda: type("St", (), {"find_by_id": lambda self, uid: _MeUser()})())
    docs = [{"id": "d1", "kind": "mfds_food", "kind_label": user_docs.KINDS["mfds_food"], "number": "2026-0012345",
             "issuer": SENTINEL, "valid_until": "2027-12-31", "status": "valid"},
            {"id": "d2", "kind": "kc", "kind_label": user_docs.KINDS["kc"], "number": "KC-77", "issuer": "",
             "valid_until": "", "status": "expired"}]
    monkeypatch.setattr(user_docs, "list_docs", lambda sid: [dict(d) for d in docs])
    monkeypatch.setattr(advanced_gate, "set_pref", lambda sid, on: False)
    return {"sentinels": [SENTINEL], "path": "/seller/me",
            "session": {"user_id": "u-me", "user_email": "me@example.com", "user_name": "Kim"},
            "api_calls": [{"method": "POST", "path": "/seller/me/docs", "json": {}},
                          {"method": "POST", "path": "/seller/me/docs", "json": {"kind": "kc"}},
                          {"method": "POST", "path": "/seller/me/docs", "json": {"kind": "kc", "number": "1", "valid_until": "soon"}},
                          {"method": "POST", "path": "/seller/me/docs/no-such-doc/delete"},
                          {"method": "POST", "path": "/seller/me/advanced", "json": {"on": True}},
                          {"method": "GET", "path": "/seller/image-translate/auto"}]}


SEEDS["seller_console.my_page"] = _my_page


def _billing(app, monkeypatch):
    """요금제 — 그려지는 데이터는 요금제 이름과 숫자뿐(no_data). 결제 콜백이 주소에 실어 보내는 두 줄과 고르기 JSON의 사유를 잰다."""
    from src.seller_console import billing_store
    monkeypatch.delenv("TOSS_CLIENT_KEY", raising=False)
    monkeypatch.delenv("TOSS_SECRET_KEY", raising=False)
    monkeypatch.setattr(billing_store, "set_plan", lambda sid, plan: None)
    return {"sentinels": [], "path": "/seller/billing?notice=Plus 요금제 결제가 완료되었습니다."
                                     "&error=결제가 완료되지 않았어요. (사유: PAY_PROCESS_CANCELED)",
            "api_calls": [{"method": "POST", "path": "/seller/billing/select", "json": {"plan": "no-such-plan"}},
                          {"method": "POST", "path": "/seller/billing/select", "json": {"plan": "plus"}},
                          {"method": "POST", "path": "/seller/billing/select", "json": {"plan": "free"}}]}


SEEDS["seller_console.billing_page"] = _billing


def _account_delete(app, monkeypatch):
    """계정 삭제 — 데이터는 가입 이메일뿐(no_data). 확인 낱말 없이 보낸 요청의 사유를 잰다(저장소는 건드리지 않는다)."""
    from src.services import account_delete
    monkeypatch.setattr(account_delete, "pending_for", lambda uid: None)
    return {"sentinels": [], "path": "/seller/me/delete", "session": {"user_id": "u-del", "user_email": "del@example.com"},
            "api_calls": [{"method": "POST", "path": "/seller/me/delete", "json": {}},
                          {"method": "POST", "path": "/seller/me/delete", "json": {"confirm": "nope"}}]}


SEEDS["seller_console.account_delete_page"] = _account_delete


def token_rows():
    """연결 키 셋 — 쓰는 키 · 90일 안 써서 만료된 키 · 삭제한 키(상태 배지 셋과 이력 표가 다 그려진다)."""
    def row(h, **more):
        return dict({"token_hash": h * 8, "token_hash_prefix": h * 2 + "...", "user_id": "u-tok", "scopes": ["collect.write", "catalog.read"],
                     "created_at": "2026-12-01T00:00:00+00:00", "last_used_at": "", "expires_at": "2027-12-01T00:00:00+00:00",
                     "revoked": False, "idle_expired": False}, **more)
    return [row("ab12"), row("cd34", idle_expired=True, last_used_at="2026-08-01T00:00:00+00:00", scopes=["markets.write"]),
            row("ef56", revoked=True)]


def _personal_tokens(app, monkeypatch):
    """연결 키 관리 — 발급 계정 이름은 사람의 값(센티널). JSON은 발급 · 삭제 실패 사유와 패스키 목록 · 삭제 사유."""
    from src.auth import account_label, passkey_store, personal_tokens
    monkeypatch.setattr(personal_tokens, "list_tokens", lambda *a, **k: token_rows())
    monkeypatch.setattr(account_label, "account_label", lambda uid: SENTINEL)

    def _boom(**_k):
        raise RuntimeError("seeded")
    monkeypatch.setattr(personal_tokens, "generate_token", _boom)
    monkeypatch.setattr(personal_tokens, "revoke_token", lambda **_k: False)
    monkeypatch.setattr(passkey_store, "list_for_user", lambda *a, **k: [
        {"credential_id": "c1", "label": "이 기기", "created_at": "2026-12-01T00:00:00+00:00", "last_used_at": ""}])
    monkeypatch.setattr(passkey_store, "delete_credential", lambda *a, **k: False)
    return {"sentinels": [SENTINEL], "path": "/seller/me/tokens", "session": {"user_id": "u-tok", "user_email": "tok@example.com"},
            "api_calls": [{"method": "POST", "path": "/seller/me/tokens/generate", "json": {}},
                          {"method": "POST", "path": "/seller/me/tokens/revoke", "json": {}},
                          {"method": "POST", "path": "/seller/me/tokens/revoke", "json": {"token_hash": "zz"}},
                          {"method": "POST", "path": "/seller/me/tokens/revoke-bulk", "json": {}},
                          {"method": "GET", "path": "/auth/passkey/list"},
                          {"method": "POST", "path": "/auth/passkey/delete", "json": {}},
                          {"method": "POST", "path": "/auth/passkey/delete", "json": {"credential_id": "c9"}},
                          {"method": "POST", "path": "/auth/passkey/register/verify", "json": {}}]}


SEEDS["seller_console.personal_tokens"] = _personal_tokens


def _notifications(path):
    def seed(app, monkeypatch):
        """알림 설정 — 그려지는 데이터는 없다(no_data). 시험 전송 · 이 브라우저 구독 JSON의 사유를 잰다(밖으로 보내지 않는다)."""
        from src.notifications import web_push
        monkeypatch.setattr(web_push, "vapid_configured", lambda: False)
        return {"sentinels": [], "path": path, "session": {"user_id": "u-ntf", "user_email": "ntf@example.com", "user_role": "seller"},
                "api_calls": [{"method": "POST", "path": "/seller/notifications/test"},
                              {"method": "POST", "path": "/seller/me/notifications/status", "json": {}},
                              {"method": "POST", "path": "/seller/me/notifications/subscribe",
                               "json": {"subscription": {"endpoint": "https://push.example/x"}}},
                              {"method": "POST", "path": "/seller/me/notifications/test"}]}
    return seed


SEEDS["seller_console.notifications"] = _notifications("/seller/notifications")
SEEDS["seller_console.me_notifications"] = _notifications("/seller/me/notifications")


# ── /seller/orders — 주문 관리 ────────────────────────────────────────────────
ORDER_SELLER = "seller-en-7"
ORDER_SESSION = {"user_id": ORDER_SELLER, "user_email": "seller7@example.com", "user_role": "seller"}
#: 주문 줄 — (주문번호, 마켓, 상태). 상태 뱃지 전부(진행 넷 · 완료 · 취소 · 되돌림 셋 · 동기화 보류 둘)와 마켓 이름 다섯이 그려진다.
ORDER_STATES = (
    ("EN-01", "coupang", "new"), ("EN-02", "smartstore", "paid"), ("EN-03", "coupang", "preparing"),
    ("EN-04", "coupang", "shipped"), ("EN-05", "smartstore", "delivered"), ("EN-06", "11st", "canceled"),
    ("EN-07", "shopify", "returned"), ("EN-08", "kohganemultishop", "exchanged"), ("EN-09", "coupang", "refund_requested"),
    ("EN-10", "coupang", "split_hold"), ("EN-11", "smartstore", "account_hold"),
)
#: 송장 전송 보류 줄 — (주문번호, 마켓, 전송 기록). 아래층(`tracking_claim.tracking_holds`)이 진짜로 문장을 만든다:
#: 처리 중 · 확인 필요 · 등록 완료(시각이 붙는다) · 쇼피파이 둘 · 재조회 중 · 기록 부족 둘 · 재조회할 수 있는 줄 둘.
ORDER_HOLDS = (
    ("EN-H1", "coupang", {"state": "sending", "until": 600}),
    ("EN-H2", "smartstore", {"state": "unknown", "until": 600}),
    ("EN-H3", "coupang", {"state": "approved", "until": 600}),
    ("EN-H4", "shopify", {"state": "approved", "until": 600}),
    ("EN-H5", "shopify", {"state": "unknown", "until": 600}),
    ("EN-H6", "coupang", {"state": "unknown", "until": -5, "checking_until": 600}),
    ("EN-H7", "coupang", {"state": "unknown", "until": -5}),
    ("EN-H8", "shopify", {"state": "unknown", "until": -5}),
    ("EN-H9", "coupang", {"state": "approved", "until": -5, "token": "t", "account": "acct", "box": "1"}),
    ("EN-H10", "smartstore", {"state": "unknown", "until": -5, "token": "t", "account": "acct"}),
)


def order_row(order_id, marketplace, status, **extra):
    row = {
        "order_id": order_id, "marketplace": marketplace, "status": status,
        "placed_at": "2026-12-18T16:01:00", "paid_at": "2026-12-18T16:02:00",
        "buyer_name_masked": "J*n", "buyer_phone_masked": "010-****-1234", "buyer_address_masked": "Seoul **",
        "total_krw": "39000", "shipping_fee_krw": "0",
        "items_json": '[{"sku":"S1","title":"%s","qty":1,"unit_price_krw":"39000","options":{}}]' % SENTINEL,
        "courier": "", "tracking_no": "", "shipped_at": "", "landed_cost_krw": "", "margin_krw": "", "margin_pct": "",
        "last_synced_at": "2026-12-18T16:05:00", "notes": "", "user_id": ORDER_SELLER,
    }
    row.update(extra)
    return row


def order_rows():
    """주문 스물한 줄 — 운송장이 적힌 줄(택배사 코드 · 택배사 이름), 원가를 적은 줄, 상품이 둘인 줄, 소싱 완료로 표시한 줄 포함."""
    rows = [order_row(oid, market, status) for oid, market, status in ORDER_STATES]
    rows[3].update(courier="CJGLS", tracking_no="123456789012")
    rows[4].update(courier="한진택배", tracking_no="987654321098")
    rows[1].update(landed_cost_krw="21000", notes="[소싱완료]")
    rows[2]["items_json"] = ('[{"sku":"S1","title":"%s","qty":1,"unit_price_krw":"20000","options":{"color":"red"}},'
                             '{"sku":"S2","title":"%s 2","qty":2,"unit_price_krw":"9500","options":{}}]' % (SENTINEL, SENTINEL))
    rows += [order_row(oid, market, "preparing") for oid, market, _rec in ORDER_HOLDS]
    return rows


def patch_orders(monkeypatch, rows=None):
    """자기 키로 주문을 읽는 셀러(쿠팡 · 스마트스토어 연결 · 송장 전송 열림)의 주문 화면 — 저장소 · 전송 기록 · 동기화 상태만 심는다.

    화면 · 주소의 코드는 진짜 그대로 돈다. 마켓은 한 번도 부르지 않는다(동기화 · 송장 주소는 씨앗이 정한 오류 갈래만 부른다)."""
    import json
    import time
    from src.db import image_translate_queue_pg as state
    from src.seller_console import net_profit
    from src.seller_console.orders import accounts, sheets_adapter, sync_service, tracking_claim

    mem = sheets_adapter._InMemoryOrders()
    mem.rows.extend(order_rows() if rows is None else rows)
    monkeypatch.setattr(sheets_adapter, "_order_backend", lambda: mem)
    monkeypatch.setattr(net_profit, "_default_find", lambda: lambda market, item: {})
    monkeypatch.setenv("SELLER_TRACKING_SEND_ENABLED", "1")
    monkeypatch.setenv("ADAPTER_DRY_RUN", "0")       # 다른 시험 파일이 불러올 때 켜 둔 시험 모드가 송장 주소의 사유를 가리지 않게(마켓은 어차피 안 부른다)
    monkeypatch.setattr(accounts, "own_markets", lambda _sid: ["coupang", "smartstore"])
    monkeypatch.setattr(accounts, "own_ready_markets", lambda _sid: ["coupang", "smartstore", "shopify"])
    now = time.time()
    records = {tracking_claim._key(market, oid): json.dumps({k: (now + v if k.endswith("until") else v) for k, v in rec.items()})
               for oid, market, rec in ORDER_HOLDS}
    monkeypatch.setattr(tracking_claim, "_fetch_many_text", lambda keys: {k: records.get(k, "{}") for k in keys})
    real_holds = tracking_claim.tracking_holds
    monkeypatch.setattr(tracking_claim, "tracking_holds", lambda orders, *, recheck=None, strict=False, owners=None: real_holds(
        orders, recheck=recheck, strict=strict, owners=None if owners is None else dict.fromkeys(owners, "acct")))
    # 동기화 상태 — 7분 전 · 실패 마켓만 다시 조회 · 일부만 완료, 자동 불러오기는 다시 시도 중, 쿠팡이 실패 목록에 있다
    monkeypatch.setattr(sync_service, "last_sync_label", lambda owner="", **_k: sync_service_label())
    monkeypatch.setattr(sync_service, "own_auto_status", lambda _owner: "paused")
    monkeypatch.setattr(sync_service, "own_sync_receipt", lambda _owner: (["coupang"], "retry-token"))
    monkeypatch.setattr(sync_service, "own_sync_progress", lambda _owner, **_k: (False, 0))
    monkeypatch.setattr(state, "_enabled", lambda: False)
    return mem


def sync_service_label():
    """`last_sync_label`이 만드는 가장 긴 줄(시각 + 꼬리 셋)."""
    return "7분 전 · 실패 마켓만 재조회 · 일부만 완료 · 최근 동기화 실패"


#: 「지금 동기화」가 받는 결과 — 마켓마다 한 갈래(완료 · 일부만 저장 · 실패). 문장은 아래층이 만드는 글자 그대로다.
ORDER_SYNC_RESULTS = {
    "coupang": {"status": "ok", "fetched": 3, "protected": 1},
    "smartstore": {"status": "partial", "fetched": 4,
                   "error": "2건 저장, 기존 발송 유지 1건, 분리배송·번호 충돌 등 1건 보류. 마켓에서 확인하세요."},
    "shopify": {"status": "fail", "error": "주문 조회 실패. 연결과 권한을 확인하세요."},
}


def order_api_calls():
    """주문 화면이 부르는 JSON 주소의 오류 · 안내 갈래 — 동기화 결과, 다시 조회, 상태 변경(못 가는 길 둘), 운송장(빈 칸 ·
    택배사 이름 · 없는 주문), 재조회, 원가, 소싱 표시, 여러 건 상태 · 운송장 · 미리보기, 수집 상태."""
    def post(path, body):
        return {"method": "POST", "path": path, "json": body}
    one = "/seller/orders/coupang/EN-01"
    return [
        post("/seller/orders/sync", {}),
        post("/seller/orders/sync/failed", {"retry_token": 5}),
        {"method": "GET", "path": "/seller/orders/sync/status"},
        post(one + "/status", {}),
        post(one + "/status", {"next_status": "delivered"}),                       # 신규접수 → 배송완료: 바로 못 간다
        post("/seller/orders/11st/EN-06/status", {"next_status": "shipped"}),       # 취소 → 배송중
        post(one + "/status", {"next_status": "canceled"}),
        post("/seller/orders/coupang/NO-SUCH/status", {"next_status": "paid"}),
        post(one + "/tracking", {}),
        post("/seller/orders/coupang/EN-03/tracking", {"courier": "CJ대한통운", "tracking_no": "123456789012"}),
        post("/seller/orders/coupang/EN-03/tracking", {"courier": "NOSUCHCODE", "tracking_no": "123456789012"}),
        post("/seller/orders/coupang/EN-03/tracking", {"courier": "KOREX", "tracking_no": "123456789012"}),
        post("/seller/orders/coupang/EN-03/tracking", {"courier": "CJGLS", "tracking_no": "12"}),
        post("/seller/orders/smartstore/EN-02/tracking", {"courier": "한진택배", "tracking_no": "123456789012"}),
        post("/seller/orders/coupang/NO-SUCH/tracking", {"courier": "CJGLS", "tracking_no": "123456789012"}),
        post(one + "/tracking/recheck", {}),
        post("/seller/orders/coupang/EN-H9/tracking/recheck", {}),
        post(one + "/cost", {"url": "not a link"}),
        post(one + "/cost", {"cost": "-5"}),
        post(one + "/cost", {"cost": "999999999999"}),
        post("/seller/orders/coupang/NO-SUCH/cost", {"cost": "1000"}),
        post("/seller/orders/coupang/NO-SUCH/sourced", {}),
        post("/seller/orders/bulk/status", {"items": []}),
        post("/seller/orders/bulk/status", {"items": [{"order_id": "EN-01", "marketplace": "coupang"}]}),
        post("/seller/orders/bulk/status", {"next_status": "delivered", "items": [
            {"order_id": "EN-01", "marketplace": "coupang"}, {"order_id": "", "marketplace": ""},
            {"order_id": "NO-SUCH", "marketplace": "coupang"}, {"order_id": "EN-06", "marketplace": "11st"}]}),
        post("/seller/orders/bulk/tracking", {"items": []}),
        post("/seller/orders/bulk/tracking", {"items": [
            {"order_id": "EN-03", "marketplace": "coupang", "courier": "", "tracking_no": ""},
            {"order_id": "EN-02", "marketplace": "smartstore", "courier": "한진택배", "tracking_no": "123456789012"}]}),
        post("/seller/orders/bulk/tracking", {"confirmed": True, "items": [
            {"order_id": "EN-03", "marketplace": "coupang", "courier": "CJGLS", "tracking_no": "123456789012"}]}),
        post("/seller/orders/bulk/tracking/preview", {"items": []}),
        post("/seller/orders/bulk/tracking/preview", {"items": ["x"]}),
        post("/seller/orders/bulk/tracking/preview", {"items": [
            {"order_id": "NO-SUCH", "marketplace": "coupang", "courier": "CJGLS", "tracking_no": "123456789012"}]}),
        post("/seller/orders/bulk/tracking/preview", {"items": [
            {"order_id": "EN-04", "marketplace": "coupang", "courier": "CJGLS", "tracking_no": "123456789012"}]}),
        post("/seller/orders/bulk/tracking/preview", {"items": [
            {"order_id": "EN-03", "marketplace": "coupang", "courier": "CJGLS", "tracking_no": "12"}]}),
        post("/seller/orders/bulk/tracking/preview", {"items": [
            {"order_id": "EN-02", "marketplace": "smartstore", "courier": "한진택배", "tracking_no": "123456789012"}]}),
        post("/seller/orders/bulk/tracking/preview", {"items": [
            {"order_id": "EN-06", "marketplace": "11st", "courier": "CJGLS", "tracking_no": "123456789012"}]}),
    ]


def _orders(app, monkeypatch):
    """주문 스물한 줄(상태 전부 · 송장 전송 보류 열 갈래) · 동기화 실패 띠 · 자동 불러오기 멈춤 안내 · 일괄 처리 띠 · 대화상자 넷이 그려진다.

    JSON 호출은 진짜 주소를 지난다 — 마켓으로 나가는 한 군데(`sync_all`)만 정해 둔 결과를 돌려준다."""
    from src.seller_console.orders import sync_service
    patch_orders(monkeypatch)
    monkeypatch.setattr(sync_service.OrderSyncService, "sync_all",
                        lambda self, **_k: {name: dict(row) for name, row in ORDER_SYNC_RESULTS.items()})
    return {"sentinels": [SENTINEL], "path": "/seller/orders?limit=100", "session": dict(ORDER_SESSION), "api_calls": order_api_calls()}


SEEDS["seller_console.orders"] = _orders


# ── /seller/messaging · /seller/cs/… — 고객 메시지 · 고객 문의 ─────────────────
MESSAGING_CHANNELS = [{"name": "email", "status": "ok"}, {"name": "telegram", "status": "error"},
                      {"name": "kakao_alimtalk", "status": "error"}, {"name": "sms", "status": "error"},
                      {"name": "line", "status": "ok"}, {"name": "line_notify", "status": "error"},
                      {"name": "whatsapp", "status": "error"}, {"name": "wechat", "status": "error"},
                      {"name": "discord", "status": "error"}, {"name": "brand_new_channel", "status": "error"}]
#: 보낸 기록 — 보냄 · 알려진 사유 셋 · 모르는 사유(원문은 내보이지 않는다) · 이름표에 없는 안내와 언어(「기타」).
MESSAGING_LOG = [
    {"sent_at": "2026-12-30T01:05:00+00:00", "locale": "ko", "channel": "kakao_alimtalk", "event": "order_shipped",
     "status": "fail", "error": "send_returned_false"},
    {"sent_at": "2026-12-30T02:10:00+00:00", "locale": "zh-CN", "channel": "email", "event": "order_received", "status": "ok", "error": ""},
    {"sent_at": "2026-12-30T02:20:00+00:00", "locale": "ja", "channel": "line_notify", "event": "refund_requested",
     "status": "fail", "error": "not_configured"},
    {"sent_at": "2026-12-30T02:30:00+00:00", "locale": "en", "channel": "sms", "event": "out_of_stock", "status": "fail", "error": "dry_run"},
    {"sent_at": "2026-12-30T02:40:00+00:00", "locale": "zh-TW", "channel": "telegram", "event": "cs_auto_reply",
     "status": "fail", "error": "no_test_recipient"},
    {"sent_at": "2026-12-30T02:50:00+00:00", "locale": "xx", "channel": "coupang_qa", "event": "something_new", "status": "ok", "error": ""},
]
#: 테스트 보내기가 돌려주는 사유 — 고른 채널마다 다른 갈래(연결 안 됨 · 받을 연락처 없음 · 모르는 원문).
MESSAGING_TEST_CAUSES = {"": "None", "sms": "no_test_recipient", "email": "SMTPAuthenticationError(535)", "line": "dry_run"}


def patch_messaging(monkeypatch):
    """채널 열(연결됨 · 미연결 · 이름표에 없는 채널)과 보낸 기록 여섯 줄을 심는다. 테스트 보내기는 밖으로 나가지 않고 사유만 돌려준다."""
    from src.messaging import router as R
    monkeypatch.setattr(R.MessageRouter, "channels_status", lambda self: [dict(c) for c in MESSAGING_CHANNELS])
    monkeypatch.setattr(R.MessageLog, "recent", lambda self, n=50: [dict(r) for r in MESSAGING_LOG])
    monkeypatch.setattr(R.MessageRouter, "test_send", lambda self, ch, loc, ev, ctx: {
        "sent": False, "channel": ch, "error": MESSAGING_TEST_CAUSES.get(ch, "not_configured")})


def _messaging(app, monkeypatch):
    """고객 메시지 — 그려지는 것은 정해진 이름뿐(no_data). JSON은 테스트 보내기의 사유 네 갈래와 기록 다시 읽기."""
    patch_messaging(monkeypatch)
    post = {"method": "POST", "path": "/seller/messaging/test"}
    return {"sentinels": [], "path": "/seller/messaging", "api_calls": [
        dict(post, json={"channel": ch, "locale": "ko", "event": "order_received"}) for ch in MESSAGING_TEST_CAUSES
    ] + [{"method": "GET", "path": "/seller/messaging/log?n=50"}]}


SEEDS["seller_console.messaging"] = _messaging

CS_STATS = {"new_24h": 3, "unanswered": 2, "urgent_unanswered": 1, "responded": 1, "avg_response_minutes": 5.0, "response_rate": 50.0}
#: 마켓 문의 자동 수집 한 줄 — 마켓마다 네 갈래(조회 완료 · 연결 확인 · 조회 오류 · 결과 미확인).
CS_MARKET_POLL = {"label": "마지막 자동 수집 12.30 10:05 KST", "details": [
    {"label": "쿠팡 조회 완료", "state": "ok"}, {"label": "스마트스토어 연결 확인", "state": "skipped"},
    {"label": "쿠팡 조회 오류", "state": "error"}, {"label": "스마트스토어 결과 미확인", "state": None}]}


def cs_rows():
    """문의 여덟 — 채널 일곱(모르는 채널 포함) · 상태 여덟 · 우선순위 셋 · 문의 종류 다섯과 모르는 종류 · 언어 넷이 다 그려진다.

    손님 이름 · 문의 원문 · 추천 답변 · 주문번호는 사람의 값이다(센티널). 첫 줄 = 여기서 답을 보낼 수 있는 쿠팡 문의(번역 실패 표시 포함)."""
    from src.cs_bot.inbox_store import CSMessage

    def row(mid, channel, status, **more):
        base = dict(message_id=mid, channel=channel, direction="in", customer_id="c-" + mid, customer_name=f"{SENTINEL} name {mid}",
                    body=f"{SENTINEL} body {mid}", category="shipping", language="ko", status=status,
                    received_at="2026-12-30T01:05:00+00:00", sla_deadline="2026-12-30T03:05:11.482913+00:00")
        return CSMessage(**dict(base, **more))
    return [
        row("m1", "coupang_qa", "open", raw_id="77", account="gogane", priority=2, order_no=f"{SENTINEL}-1001",
            suggested_reply=f"{SENTINEL} suggested [번역 검수 필요]"),
        row("m2", "naver_qa", "market_check", raw_id="88", account="chezgoga", priority=1, category="refund",
            final_reply=f"{SENTINEL} draft"),
        row("m3", "naver_talk", "in_progress", category="size", language="ja"),
        row("m4", "email_imap", "sent", category="stock", language="en", responded_at="2026-12-30T01:10:00+00:00",
            suggested_reply=f"{SENTINEL} suggested", final_reply=f"{SENTINEL} suggested"),
        row("m5", "telegram", "auto_handled", category="general", language="zh"),
        row("m6", "eleven_qa", "closed", category="weird_new", language="xx"),
        row("m7", "kakao", "elsewhere", category=""),
        row("m8", "brand_new_channel", "resolved"),
    ]


def patch_cs(monkeypatch, rows=None):
    """문의 줄 · 24시간 숫자 · 마켓 문의 수집 한 줄 · 자주 묻는 질문 · 고쳐 쓰면 좋은 답변을 심는다(저장소 · 마켓에는 가지 않는다)."""
    import tempfile
    from src.cs_bot import faq_store, scheduler
    from src.cs_bot import quality_logger as Q
    from src.cs_bot.inbox_store import InboxStore
    tmp = tempfile.mkdtemp(prefix="kgp-cs-seed-")
    for env, name in (("CS_FAQ_FALLBACK_PATH", "cs_faq.jsonl"), ("CS_INBOX_FALLBACK_PATH", "cs_inbox.jsonl"),
                      ("CS_QUALITY_FALLBACK_PATH", "cs_quality.jsonl")):
        monkeypatch.setenv(env, f"{tmp}/{name}")
    rows = cs_rows() if rows is None else rows
    by_id = {r.message_id: r for r in rows}

    def listing(self, status=None, channel=None, limit=200, **_kw):
        return [r for r in rows if (not status or r.status == status) and (not channel or r.channel == channel)][:limit]
    monkeypatch.setattr(InboxStore, "list_messages", listing)
    monkeypatch.setattr(InboxStore, "get", lambda self, mid: by_id.get(mid), raising=False)
    monkeypatch.setattr(InboxStore, "stats_24h", lambda self: dict(CS_STATS))
    monkeypatch.setattr(scheduler, "market_poll_status", lambda: {"label": CS_MARKET_POLL["label"],
                                                                 "details": [dict(d) for d in CS_MARKET_POLL["details"]]})
    faqs = [faq_store.FAQEntry(faq_id=f"faq_seed{i:04d}", category=cat, language=lang, question=f"{SENTINEL} question {i}",
                               keywords=[f"{SENTINEL} keyword {i}"], answer_template=f"{SENTINEL} answer {i}")
            for i, (cat, lang) in enumerate((("refund", "ko"), ("shipping", "ja"), ("size", "en"), ("stock", "zh"),
                                             ("general", "zh-TW"), ("weird_new", "xx")))]
    monkeypatch.setattr(faq_store.FAQStore, "list_all", lambda self, **_kw: list(faqs))
    monkeypatch.setattr(faq_store.FAQStore, "search_by_keywords", lambda self, text, **_kw: list(faqs[:2]))
    monkeypatch.setattr(Q, "get_low_quality_records", lambda threshold=0.5, limit=20: [
        {"faq": faqs[0], "score": 0.31, "hits": 4, "last_final": f"{SENTINEL} last reply"},
        {"faq": faqs[2], "score": 0.1, "hits": 1, "last_final": ""}])
    return rows


def _cs(path, sentinel=True):
    def seed(app, monkeypatch):
        """고객 문의 화면 — 문의 여덟 줄과 질문 여섯을 심고 그린다. 숫자와 정해진 이름만 그리는 화면(통계 · 답변 기한)은 센티널이 없다."""
        patch_cs(monkeypatch)
        return {"sentinels": [SENTINEL] if sentinel else [], "path": path, "api_calls": []}
    return seed


SEEDS["seller_console.cs_inbox"] = _cs("/seller/cs/inbox?msg=m1")
SEEDS["seller_console.cs_mobile"] = _cs("/seller/cs/mobile")
SEEDS["seller_console.cs_stats"] = _cs("/seller/cs/stats", sentinel=False)
SEEDS["seller_console.cs_sla"] = _cs("/seller/cs/sla", sentinel=False)
SEEDS["seller_console.cs_faq"] = _cs("/seller/cs/faq?preview=" + "refund")
SEEDS["seller_console.cs_quality"] = _cs("/seller/cs/quality")
