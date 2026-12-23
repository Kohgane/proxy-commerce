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
                    f.update(from_global=True, display="(서버 환경변수)")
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
            dict(post, path="/seller/markets/connect/coupang/lookup", json={}),             # 키 없음
            dict(post, path="/seller/markets/connect/coupang/gogane/profile", json={"values": {"NOT_SHIPPING": "1"}}),
            dict(post, path="/seller/markets/connect/coupang/gogane/profile", json={"values": {}}),
        ]}
    return seed


SEEDS["seller_console.markets_connect"] = _connect("/seller/markets/connect")
SEEDS["seller_console.markets_connect_one"] = _connect("/seller/markets/connect/coupang")
