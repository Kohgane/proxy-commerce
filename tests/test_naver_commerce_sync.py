from __future__ import annotations

import importlib.util
import uuid
from pathlib import Path

import bcrypt
import pytest


MODULE_PATH = Path(__file__).resolve().parents[1] / "automation" / "api_sync" / "naver_commerce_sync.py"


def _load_module(monkeypatch, **env_overrides):
    required = {
        "NAVER_COMMERCE_CLIENT_ID": "cid",
        "NAVER_COMMERCE_CLIENT_SECRET": bcrypt.gensalt().decode("utf-8"),
        "WC_URL": "https://wc.example.com",
        "WC_KEY": "key",
        "WC_SECRET": "secret",
        "DRY_RUN": "true",
    }
    for key in ("NAVER_HTTPS_PROXY", "QUOTAGUARD_URL", "HTTPS_PROXY", "https_proxy"):
        monkeypatch.delenv(key, raising=False)
    for k, v in {**required, **env_overrides}.items():
        monkeypatch.setenv(k, v)

    module_name = f"naver_commerce_sync_test_{uuid.uuid4().hex}"
    spec = importlib.util.spec_from_file_location(module_name, MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


def test_get_naver_token_uses_explicit_proxy(monkeypatch):
    proxy_url = "******xxxx.quotaguard.com:9293"
    mod = _load_module(monkeypatch, NAVER_HTTPS_PROXY=proxy_url)
    captured = {}

    class FakeResponse:
        status_code = 200
        text = ""

        @staticmethod
        def json():
            return {"access_token": "token-123"}

    def fake_post(url, data=None, timeout=None, proxies=None):
        captured["proxies"] = proxies
        return FakeResponse()

    monkeypatch.setattr(mod.requests, "post", fake_post)
    assert mod.get_naver_token() == "token-123"
    assert captured["proxies"] == {
        "https": proxy_url,
        "http": proxy_url,
    }


def test_get_naver_products_uses_quotaguard_proxy(monkeypatch):
    proxy_url = "******proxy.example.com:9293"
    mod = _load_module(monkeypatch, QUOTAGUARD_URL=proxy_url)
    captured = {}

    class FakeResponse:
        status_code = 200

        @staticmethod
        def json():
            return {"contents": []}

    def fake_post(url, headers=None, json=None, timeout=None, proxies=None):
        captured["proxies"] = proxies
        return FakeResponse()

    monkeypatch.setattr(mod.requests, "post", fake_post)
    mod.get_naver_products("token")
    assert captured["proxies"] == {
        "https": proxy_url,
        "http": proxy_url,
    }


def test_naver_proxy_unset_passes_none(monkeypatch):
    mod = _load_module(monkeypatch)
    captured = {}

    class FakeResponse:
        status_code = 200

        @staticmethod
        def json():
            return {"ok": True}

    def fake_get(url, headers=None, timeout=None, proxies=None):
        captured["proxies"] = proxies
        return FakeResponse()

    monkeypatch.setattr(mod.requests, "get", fake_get)
    mod.get_naver_product_detail("token", "123")
    assert captured["proxies"] is None


def test_woocommerce_calls_do_not_use_proxy(monkeypatch):
    mod = _load_module(monkeypatch, NAVER_HTTPS_PROXY="******proxy.example.com:9293")
    captured = {}

    class FakeResponse:
        status_code = 200

        @staticmethod
        def json():
            return []

    def fake_session_get(url, params=None, timeout=None):
        captured["called"] = True
        captured["params"] = params
        return FakeResponse()

    monkeypatch.setattr(mod.session, "get", fake_session_get)
    mod.preload_wc_categories()
    assert captured["called"] is True
    assert captured["params"]["per_page"] == 100


def test_get_naver_token_ip_not_allowed_diagnostic(monkeypatch, capsys):
    mod = _load_module(monkeypatch)

    class FakeResponse:
        status_code = 403
        text = '{"code":"GW.IP_NOT_ALLOWED","message":"호출이 허용되지 않은 IP입니다."}'

        @staticmethod
        def json():
            return {"code": "GW.IP_NOT_ALLOWED", "message": "호출이 허용되지 않은 IP입니다."}

    monkeypatch.setattr(mod.requests, "post", lambda *args, **kwargs: FakeResponse())

    assert mod.get_naver_token() is None
    out = capsys.readouterr().out
    assert "GW.IP_NOT_ALLOWED" in out
    assert "허용되지 않은 IP" in out
    assert mod.LAST_TOKEN_ERROR_CODE == "GW.IP_NOT_ALLOWED"


class SyncResponse:
    def __init__(self, status=200, payload=None, bad_json=False):
        self.status_code = status
        self.payload = payload
        self.bad_json = bad_json

    def json(self):
        if self.bad_json:
            raise ValueError("not JSON")
        return self.payload


@pytest.mark.parametrize("response", [
    SyncResponse(403, {"code": "FORBIDDEN"}),
    SyncResponse(429, {}),
    SyncResponse(500, {}),
    SyncResponse(payload={}, bad_json=True),
    SyncResponse(payload={}),
    SyncResponse(payload=[]),
    SyncResponse(payload={"contents": {}}),
    SyncResponse(payload={"contents": [None]}),
    SyncResponse(payload={"contents": [], "totalElements": "2"}),
])
def test_source_read_failure_is_not_an_empty_catalog(monkeypatch, response):
    mod = _load_module(monkeypatch)
    monkeypatch.setattr(mod.requests, "post", lambda *a, **kw: response)
    with pytest.raises(RuntimeError, match="네이버 상품 조회 실패"):
        mod.get_naver_products("test-token")


def test_source_timeout_is_not_empty_and_does_not_expose_request(monkeypatch):
    mod = _load_module(monkeypatch)
    def fail(*a, **kw):
        raise mod.requests.Timeout("private request details")
    monkeypatch.setattr(mod.requests, "post", fail)
    with pytest.raises(RuntimeError, match="Timeout") as exc:
        mod.get_naver_products("test-token")
    assert "private request details" not in str(exc.value)


def _main_no_network(monkeypatch, mod):
    monkeypatch.setattr(mod, "get_outbound_ip", lambda: None)
    monkeypatch.setattr(mod, "get_naver_token", lambda: "test-token")
    monkeypatch.setattr(mod.time, "sleep", lambda _: None)
    def forbidden(*a, **kw):
        pytest.fail("unexpected destination or notification request")
    monkeypatch.setattr(mod.session, "get", forbidden)
    monkeypatch.setattr(mod.session, "post", forbidden)
    return forbidden


@pytest.mark.parametrize("fail_on_page", [1, 2])
def test_failed_source_page_stops_before_destination(monkeypatch, capsys, fail_on_page):
    mod = _load_module(monkeypatch, DRY_RUN="false")
    _main_no_network(monkeypatch, mod)
    calls = []
    def source(*a, **kw):
        page = kw["json"]["page"]
        calls.append(page)
        if page == fail_on_page:
            return SyncResponse(503, {})
        return SyncResponse(payload={"contents": [{"name": "one"}], "totalElements": 2})
    monkeypatch.setattr(mod.requests, "post", source)
    with pytest.raises(RuntimeError, match="HTTP 503"):
        mod.main()
    assert calls == list(range(1, fail_on_page + 1))
    assert "✅ 완료" not in capsys.readouterr().out


def test_zero_products_is_a_failure_and_never_touches_the_destination(monkeypatch, capsys):
    """★ 감독 12-10 밤 3 · 운영 원문 「📦 총 0개 가져옴」 — 판매중이 수백 건인 스토어에서 매일 success 로 끝났다.

    0건은 「대상 없음」이 아니라 조회가 잘못된 것 — 실패로 끝내고 멀티샵은 부르지 않는다(_main_no_network 가 부르면 깨뜨린다).
    """
    mod = _load_module(monkeypatch, DRY_RUN="false")
    _main_no_network(monkeypatch, mod)
    monkeypatch.setattr(mod.requests, "post",
                        lambda *a, **kw: SyncResponse(payload={"contents": [], "totalElements": 0}))
    with pytest.raises(SystemExit) as e:
        mod.main()
    out = capsys.readouterr().out
    assert e.value.code == 1 and "0건으로 조회" in out and "totalElements 0" in out and "✅ 완료" not in out


def test_probe_reads_one_row_with_each_condition_and_never_touches_the_destination(monkeypatch, capsys):
    """시험 조회(NAVER_SYNC_PROBE) — 지금 조건과 조건 최소를 한 쪽씩. 상태 코드·건수·칸 이름만 찍는다."""
    mod = _load_module(monkeypatch, DRY_RUN="false", NAVER_SYNC_PROBE="true")
    _main_no_network(monkeypatch, mod)
    row = {"originProductNo": 1, "channelProducts": [{"channelProductNo": 2, "name": "상품"}]}
    sent = []

    def source(*a, **kw):
        sent.append(kw["json"])
        return SyncResponse(payload={"contents": [], "totalElements": 0} if "searchKeywordType" in kw["json"]
                            else {"contents": [row], "totalElements": 977})
    monkeypatch.setattr(mod.requests, "post", source)
    with pytest.raises(SystemExit) as e:
        mod.main()
    out = capsys.readouterr().out
    assert e.value.code == 0  # 현재 사용하는 최소 조건은 상품을 읽었다
    assert "[이전 조건] HTTP 200 · totalElements 0 · contents 0" in out
    assert "totalElements 977 · contents 1" in out and "channelProducts[0] 칸 ['channelProductNo', 'name']" in out
    assert sent == [{"productStatusTypes": ["SALE"], "page": 1, "size": 1, "searchKeywordType": "CHANNEL_PRODUCT_NO", "orderType": "NO"},
                    {"productStatusTypes": ["SALE"], "page": 1, "size": 1}]


def test_probe_prints_the_refusal_code_when_the_search_is_refused(monkeypatch, capsys):
    mod = _load_module(monkeypatch, DRY_RUN="false", NAVER_SYNC_PROBE="true")
    _main_no_network(monkeypatch, mod)
    refused = SyncResponse(400, {"code": "BAD_REQUEST", "message": "searchKeywordType 값 확인"})
    refused.text = '{"code":"BAD_REQUEST"}'
    monkeypatch.setattr(mod.requests, "post", lambda *a, **kw: refused)
    with pytest.raises(SystemExit) as e:
        mod.main()
    out = capsys.readouterr().out
    assert e.value.code == 1 and "HTTP 400" in out and "BAD_REQUEST searchKeywordType 값 확인" in out


def test_empty_page_with_remaining_total_is_not_success(monkeypatch):
    mod = _load_module(monkeypatch, DRY_RUN="false")
    _main_no_network(monkeypatch, mod)
    monkeypatch.setattr(mod.requests, "post",
                        lambda *a, **kw: SyncResponse(payload={"contents": [], "totalElements": 2}))
    with pytest.raises(RuntimeError, match="빈 페이지"):
        mod.main()


@pytest.mark.parametrize("reader", ["preload_wc_categories", "preload_wc_skus"])
@pytest.mark.parametrize("response", [
    SyncResponse(403, {}), SyncResponse(500, {}),
    SyncResponse(payload={}, bad_json=True), SyncResponse(payload={}),
])
def test_incomplete_destination_cache_is_not_success(monkeypatch, reader, response):
    mod = _load_module(monkeypatch)
    monkeypatch.setattr(mod.session, "get", lambda *a, **kw: response)
    with pytest.raises(RuntimeError, match="WC 목록 조회 실패"):
        getattr(mod, reader)()


def test_dry_run_guards_all_write_helpers(monkeypatch):
    mod = _load_module(monkeypatch, DRY_RUN="true",
                       TELEGRAM_BOT_TOKEN="test", TELEGRAM_CHAT_ID="test")
    def forbidden(*a, **kw):
        pytest.fail("dry run attempted a write")
    monkeypatch.setattr(mod.session, "post", forbidden)
    monkeypatch.setattr(mod.requests, "post", forbidden)
    mod.category_cache["known__0"] = 123
    assert mod.get_or_create_wc_category("known") == 123
    assert mod.get_or_create_wc_category("new") is None
    assert mod.create_wc_product({"name": "new"}) == (False, None)
    mod.telegram_send("test")


@pytest.mark.parametrize("dry_run", ["true", "false"])
def test_complete_source_and_cache_keep_preview_and_live_contract(monkeypatch, capsys, dry_run):
    mod = _load_module(monkeypatch, DRY_RUN=dry_run)
    _main_no_network(monkeypatch, mod)
    item = {"channelProductNo": 123, "name": "Test perfume", "salePrice": 10000,
            "stockQuantity": 2, "wholeCategoryName": "화장품/미용>향수"}
    monkeypatch.setattr(mod.requests, "post",
                        lambda *a, **kw: SyncResponse(payload={"contents": [item], "totalElements": 1}))
    monkeypatch.setattr(mod.session, "get", lambda *a, **kw: SyncResponse(payload=[]))
    writes = []
    def post(url, json=None, timeout=None):
        writes.append((url, json))
        return SyncResponse(201, {"id": len(writes)})
    monkeypatch.setattr(mod.session, "post", post)
    mod.main()
    out = capsys.readouterr().out
    if dry_run == "true":
        assert writes == []
        assert "신규(예정): 1개" in out
    else:
        products = [body for url, body in writes if url.endswith("/products")]
        assert len(products) == 1
        assert products[0]["sku"] == "KGN-123"
        assert products[0]["stock_quantity"] == 2
        assert "신규: 1개" in out


def test_destination_second_page_failure_prevents_all_writes(monkeypatch):
    mod = _load_module(monkeypatch, DRY_RUN="false")
    _main_no_network(monkeypatch, mod)
    monkeypatch.setattr(mod.requests, "post",
                        lambda *a, **kw: SyncResponse(payload={"contents": [{"name": "one"}], "totalElements": 1}))
    def cache(url, params=None, timeout=None):
        if url.endswith("/categories"):
            return SyncResponse(payload=[])
        if params["page"] == 1:
            return SyncResponse(payload=[{"sku": str(i)} for i in range(100)])
        return SyncResponse(503, {})
    monkeypatch.setattr(mod.session, "get", cache)
    with pytest.raises(RuntimeError, match="WC 목록 조회 실패: HTTP 503"):
        mod.main()


@pytest.mark.parametrize("page,size", [(1, 100), (2, 50)])
def test_source_search_uses_live_verified_minimal_conditions(monkeypatch, page, size):
    mod = _load_module(monkeypatch)
    def source(url, **kw):
        assert url.endswith("/external/v1/products/search")
        assert kw["json"] == {"productStatusTypes": ["SALE"], "page": page, "size": size}
        return SyncResponse(payload={"contents": [{"originProductNo": 1}], "totalElements": 991})
    monkeypatch.setattr(mod.requests, "post", source)
    assert mod.get_naver_products("token", page=page, size=size)["totalElements"] == 991


def test_rows_that_cannot_be_read_are_counted_and_an_all_skipped_run_is_a_failure(monkeypatch, capsys):
    """받은 줄에서 이름을 한 줄도 못 읽으면 성공이 아니다(응답 꼴이 또 바뀔 때의 가드 — 12-12~12-15 예약 4회가 「신규 0」으로 성공 처리됐던 것)."""
    mod = _load_module(monkeypatch, DRY_RUN="true")
    _main_no_network(monkeypatch, mod)
    rows = [{"originProductNo": i, "somewhereElse": [{"channelProductNo": 100 + i, "name": f"상품 {i}", "salePrice": 1000}]} for i in range(3)]
    monkeypatch.setattr(mod.requests, "post", lambda *a, **kw: SyncResponse(payload={"contents": rows, "totalElements": 3}))
    monkeypatch.setattr(mod.session, "get", lambda *a, **kw: SyncResponse(payload=[]))
    with pytest.raises(SystemExit) as e:
        mod.main()
    out = capsys.readouterr().out
    assert e.value.code == 1 and "건너뜀(이름·상품번호 없음): 3개 / 받은 3개" in out
    assert "한 줄도 처리하지 못했습니다" in out and "somewhereElse" in out and "신규(예정)" not in out


def test_a_run_that_handles_some_rows_reports_the_skipped_ones_and_succeeds(monkeypatch, capsys):
    mod = _load_module(monkeypatch, DRY_RUN="true")
    _main_no_network(monkeypatch, mod)
    rows = [{"channelProductNo": 123, "name": "Test perfume", "salePrice": 10000, "stockQuantity": 2, "wholeCategoryName": "화장품/미용>향수"},
            {"originProductNo": 9, "channelProducts": [{"channelProductNo": 124}]}]
    monkeypatch.setattr(mod.requests, "post", lambda *a, **kw: SyncResponse(payload={"contents": rows, "totalElements": 2}))
    monkeypatch.setattr(mod.session, "get", lambda *a, **kw: SyncResponse(payload=[]))
    mod.main()
    out = capsys.readouterr().out
    assert "건너뜀(이름·상품번호 없음): 1개 / 받은 2개" in out and "신규(예정): 1개" in out


# ── 오너 12-15 「4는 고치고」 — 운영 응답 꼴(이름·값이 channelProducts 아래)을 읽는다 ─────────────────────────

def _prod_row(origin, ch_no, name, price=50000, stock=3, cat="화장품/미용>향수", code="", img="https://shop-phinf.pstatic.net/a.jpg", **more):
    return {"originProductNo": origin, "channelProducts": [{"channelProductNo": ch_no, "channelServiceType": "STOREFARM", "name": name, "salePrice": price,
                                                           "stockQuantity": stock, "wholeCategoryName": cat, "sellerManagementCode": code,
                                                           "representativeImage": {"url": img}, "statusType": "SALE", **more}]}


@pytest.mark.parametrize("dry_run", ["true", "false"])
def test_rows_in_the_shape_production_returns_are_read(monkeypatch, capsys, dry_run):
    mod = _load_module(monkeypatch, DRY_RUN=dry_run)
    _main_no_network(monkeypatch, mod)
    rows = [_prod_row(1, 101, "향수 A", 30000, 2, code="SKU-A"), _prod_row(2, 102, "향수 B", 40000, 0)]
    monkeypatch.setattr(mod.requests, "post", lambda *a, **kw: SyncResponse(payload={"contents": rows, "totalElements": 2}))
    monkeypatch.setattr(mod.session, "get", lambda *a, **kw: SyncResponse(payload=[]))
    writes = []
    def post(url, json=None, timeout=None):
        writes.append((url, json))
        return SyncResponse(201, {"id": len(writes)})
    monkeypatch.setattr(mod.session, "post", post)
    mod.main()
    out = capsys.readouterr().out
    assert "건너뜀(이름·상품번호 없음): 0개 / 받은 2개" in out
    if dry_run == "true":
        assert writes == [] and "신규(예정): 2개" in out
    else:
        products = {body["sku"]: body for url, body in writes if url.endswith("/products")}
        assert set(products) == {"KGN-SKU-A", "KGN-102"}                       # 관리 코드가 있으면 그것, 없으면 채널 번호
        assert products["KGN-SKU-A"]["name"] == "향수 A" and products["KGN-SKU-A"]["stock_quantity"] == 2
        assert products["KGN-SKU-A"]["images"] == [{"src": "https://shop-phinf.pstatic.net/a.jpg"}]
        assert products["KGN-102"]["stock_status"] == "outofstock"


def test_the_smartstore_channel_is_the_one_read_when_a_row_has_several(monkeypatch):
    mod = _load_module(monkeypatch)
    row = {"originProductNo": 7, "channelProducts": [{"channelProductNo": 900, "channelServiceType": "WINDOW", "name": "윈도 채널 이름"},
                                                     {"channelProductNo": 901, "channelServiceType": "STOREFARM", "name": "스토어 이름", "salePrice": 1000}]}
    flat = mod.flatten_row(row)
    assert flat["channelProductNo"] == 901 and flat["name"] == "스토어 이름" and flat["originProductNo"] == 7


def test_a_flat_row_and_a_row_without_channels_are_left_as_they_are(monkeypatch):
    mod = _load_module(monkeypatch)
    flat = {"channelProductNo": 1, "name": "맨 위 이름"}
    assert mod.flatten_row(flat) == flat
    assert mod.flatten_row({"originProductNo": 2, "channelProducts": []}) == {"originProductNo": 2, "channelProducts": []}
    assert mod.flatten_row(None) == {}


def test_a_product_already_in_the_shop_is_not_created_again(monkeypatch, capsys):
    mod = _load_module(monkeypatch, DRY_RUN="false")
    _main_no_network(monkeypatch, mod)
    rows = [_prod_row(1, 101, "향수 A", code="SKU-A"), _prod_row(2, 102, "향수 B", code="SKU-B")]
    monkeypatch.setattr(mod.requests, "post", lambda *a, **kw: SyncResponse(payload={"contents": rows, "totalElements": 2}))
    monkeypatch.setattr(mod.session, "get", lambda *a, **kw: SyncResponse(payload=[]))
    monkeypatch.setattr(mod, "preload_wc_skus", lambda: mod.sku_cache.add("KGN-SKU-A"))
    writes = []
    monkeypatch.setattr(mod.session, "post", lambda url, json=None, timeout=None: (writes.append((url, json)), SyncResponse(201, {"id": 1}))[1])
    mod.main()
    out = capsys.readouterr().out
    assert [b["sku"] for u, b in writes if u.endswith("/products")] == ["KGN-SKU-B"] and "기존: 1개" in out
