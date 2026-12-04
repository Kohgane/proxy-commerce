"""12-04 저녁 감독 1a — 새로 가입한 남의 계정 대시보드·목록에 오너 스토어 이름(고가네·우주대행·셰고가·고코스모스)이 뜨면 안 된다.
원인: `home_bundles.MARKET_ROWS`·`listing_status.BADGE_SLOTS`가 오너 서버 공유 계정 4개를 고정으로 누구에게나 그렸다(연결 점도 오너 서버 자격)."""
import re

from src.seller_console import collect_history_store as S
from src.seller_console import home_bundles as H
from src.seller_console import listing_status as MS

OWNER_NAMES = ("고가네", "우주대행", "셰고가", "고코스모스")
REC = [{"market": "coupang", "market_label": "쿠팡", "product_id": "1", "at": "2026-12-01T00:00:00+00:00",
        "review": {"state": "approved", "checked_at": "2026-12-01T01:00:00+00:00"}},
       {"market": "smartstore", "market_label": "스마트스토어", "product_id": "2", "at": "2026-12-01T00:00:00+00:00",
        "review": {"state": "pending"}}]


def _client(uid):
    from src.order_webhook import app
    app.config["TESTING"] = True
    c = app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = uid
        s["user_email"] = f"{uid}@example.com"
    return c


def _add(uid):
    r = S.append(source="share", url="https://shop.example.com/products/a", title="세라믹 드리퍼", image="", price="34.00", currency="USD",
                 extra={"uploaded": REC}, seller_id=uid)
    return r[0] if isinstance(r, tuple) else r


def test_public_signup_dashboard_has_no_owner_store_names_only_my_markets(monkeypatch):
    from src.seller_console import views as V
    monkeypatch.setattr(V, "_shared_markets", lambda: False)
    uid = "u-1204e-new"
    _add(uid)
    m = H.build({uid}, shared=False, seller_id=uid)["markets"]
    assert [(r["name"], r["market_ko"], r["sale"], r["wait"]) for r in m["rows"]] == [("내 스토어", "쿠팡", 1, 0), ("내 스토어", "스마트스토어", 0, 1)]
    html = _client(uid).get("/seller/").get_data(as_text=True)
    block = html[html.index('data-role="hb-markets"'):]
    block = block[:block.index("</section>")]
    assert not any(n in block for n in OWNER_NAMES) and "내 스토어" in block
    assert "mk=coupang&amp;mst=sale" in block                       # 숫자 칸 → 그 마켓 상품 목록(공개 가입자 칸)
    lst = _client(uid).get("/seller/collect/history?mk=coupang&mst=sale&days=3650").get_data(as_text=True)
    assert "세라믹 드리퍼" in lst


def test_public_signup_list_badges_are_market_names_not_owner_slots(monkeypatch):
    from src.seller_console import views as V
    monkeypatch.setattr(V, "_shared_markets", lambda: False)
    uid = "u-1204e-list"
    iid = _add(uid)
    html = _client(uid).get("/seller/collect/history?days=3650").get_data(as_text=True)
    row = html[html.index(f'data-item-id="{iid}"'):]
    row = row[:row.index("</tr>")]
    assert 'data-role="mk-slot-empty"' not in row and not any(n in row for n in OWNER_NAMES)
    assert re.findall(r'<span class="mk-short">([^<]*)</span>', row) == ["쿠", "스"]
    assert [b["name"] for b in MS.badge_slots({"uploaded": REC}, fixed=False)] == ["쿠팡", "스마트스토어"]


def test_shared_owner_keeps_four_account_rows():
    m = H.build(set(), shared=True)["markets"]
    assert [r["name"] for r in m["rows"]] == list(OWNER_NAMES)


def test_public_signup_recent_lines_and_editor_have_no_owner_names():
    """같은 유형 — 대시보드 「최근 동작」(「고가네 상태 조회」)·편집 업로드 타일(「코가네멀티샵」)도 공개 가입자에겐 마켓 이름만."""
    uid = "u-1204e-recent"
    iid = _add(uid)
    html = _client(uid).get("/seller/").get_data(as_text=True)
    rec = html[html.index('data-role="hb-recent-row"'):]
    rec = rec[:rec.index("</section>")]
    assert "쿠팡 상태 조회 → 승인완료" in rec and not any(n in rec for n in OWNER_NAMES)
    ed = _client(uid).get(f"/seller/collect/preview/{iid}?drawer=1").get_data(as_text=True)
    assert "코가네멀티샵" not in ed and "WooCommerce" in ed
    from src.seller_console.upload_dispatcher import MARKET_LABELS
    from src.order_webhook import app
    with app.test_request_context("/"):
        assert MARKET_LABELS.get("woocommerce") == "WooCommerce" and MS.woo_label() == "WooCommerce"


def test_shared_and_batch_keep_account_names(monkeypatch):
    from src.seller_console.attention import recent_events
    ex = {"uploaded": REC}
    import flask
    monkeypatch.setattr(flask, "has_request_context", lambda: False)   # 요청 밖(배치·요약) — 앞 테스트가 남긴 요청 문맥과 상관없이
    assert any(e["text"] == "고가네 상태 조회 → 승인완료" for e in recent_events(ex))     # 요청 밖 = 계정 이름
    monkeypatch.undo()
    from src.order_webhook import app
    with app.test_request_context("/"):
        assert any(e["text"] == "쿠팡 상태 조회 → 승인완료" for e in recent_events(ex))   # 비로그인 요청 = 마켓 이름
        monkeypatch.setattr(MS, "show_account_names", lambda: True)
        assert any(e["text"] == "고가네 상태 조회 → 승인완료" for e in recent_events(ex))
        assert MS.woo_label() == "코가네멀티샵"
