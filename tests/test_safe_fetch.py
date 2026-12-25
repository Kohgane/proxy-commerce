"""사용자가 준 주소를 서버가 읽을 때 — 공개 인터넷 주소에만 붙는다."""
import http.server
import socket
import threading
import urllib.request

import pytest
import requests

from src.utils import safe_fetch as sf


@pytest.fixture
def local_server():
    hits = []

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):                                        # noqa: N802
            hits.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"inside")

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1], hits
    srv.shutdown()
    srv.server_close()


def _resolve_to(monkeypatch, table):
    """이름 풀이를 정해 준다(바깥 DNS를 부르지 않는다)."""
    real = socket.getaddrinfo

    def fake(host, port, *a, **k):
        ips = table.get(host)
        if ips is None:
            return real(host, port, *a, **k)
        return [(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port)) for ip in ips]
    monkeypatch.setattr(socket, "getaddrinfo", fake)


@pytest.mark.parametrize("url", [
    "file:///etc/hosts", "ftp://shop.example/a", "//shop.example/a", "", None, "http://", "http://localhost/a", "http://LOCALHOST./a",
    "http://127.0.0.1/", "http://127.1/", "http://2130706433/", "http://0x7f000001/", "http://10.0.0.1/", "http://192.168.0.1/",
    "http://169.254.1.1/", "http://100.64.0.1/", "http://0.0.0.0/", "http://224.0.0.1/", "http://[::1]/", "http://[fd00::1]/",
    "http://[fe80::1]/", "http://[::ffff:127.0.0.1]/", "http://[64:ff9b::7f00:1]/", "http://db.internal/", "http://[bad/", "http://[::127.0.0.1]/", "http://[fec0::1]/",
])
def test_first_check_refuses_non_public(url):
    assert sf.looks_public(url) is False
    called = []
    with pytest.raises(requests.exceptions.RequestException):
        sf.guarded(lambda u, **k: called.append(u), url)
    assert called == []


@pytest.mark.parametrize("url", ["https://www.amazon.com/dp/B0", "http://8.8.8.8/a", "https://10x10.co.kr/shop", "https://fdshop.com/a",
                                 "https://127shop.example/a", "https://[2606:4700:4700::1111]/a", "https://한글몰.com/a"])
def test_first_check_passes_real_shops(url):
    assert sf.looks_public(url) is True


def test_a_name_pointing_inside_is_not_connected(local_server, monkeypatch):
    port, hits = local_server
    _resolve_to(monkeypatch, {"shop.example": ["127.0.0.1"], "mixed.example": ["8.8.8.8", "127.0.0.1"]})
    for host in ("shop.example", "mixed.example"):
        url = f"http://{host}:{port}/x"
        with pytest.raises(requests.exceptions.ConnectionError):
            sf.guarded(requests.get, url, timeout=3)
        with pytest.raises(requests.exceptions.ConnectionError):
            sf.guarded(requests.Session().get, url, timeout=3)
        with pytest.raises(OSError):
            sf.guarded(urllib.request.urlopen, urllib.request.Request(url), timeout=3)
    assert hits == []


def test_every_redirect_hop_is_checked(local_server, monkeypatch):
    """첫 주소는 공개, 옮겨 간 주소는 안쪽 — 두 번째 연결에서 멈춘다."""
    port, hits = local_server
    _resolve_to(monkeypatch, {"shop.example": ["93.184.216.34"], "inside.example": ["127.0.0.1"]})

    seen = []
    real_send = requests.adapters.HTTPAdapter.send

    def send(self, request, **kw):
        seen.append(request.url)
        if "shop.example" in request.url:
            r = requests.Response()
            r.status_code, r.url, r.request = 302, request.url, request
            r.headers["Location"] = f"http://inside.example:{port}/secret"
            r.raw = __import__("io").BytesIO(b"")
            r.connection = self
            return r
        return real_send(self, request, **kw)
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    with pytest.raises(requests.exceptions.ConnectionError):
        sf.guarded(requests.get, "http://shop.example/p", timeout=3)
    assert len(seen) == 2 and hits == []


def test_connects_to_the_number_it_checked(monkeypatch):
    """검사한 번호로 붙는다 — 이름을 두 번 풀지 않는다."""
    _resolve_to(monkeypatch, {"shop.example": ["93.184.216.34"]})
    got = []

    def orig(addr, *a, **k):
        got.append(addr)
        raise OSError("closed")
    wrapped = sf._wrap(orig)
    with sf.public_only(), pytest.raises(OSError):
        wrapped(("shop.example", 443), 3)
    assert got == [("93.184.216.34", 443)]


def test_other_calls_are_untouched(local_server):
    """표시 밖의 호출(우리 서버 자신 · 마켓 · 릴레이)은 그대로다 — 그리고 검사가 끝나면 표시가 꺼진다."""
    port, hits = local_server
    with pytest.raises(requests.exceptions.RequestException):
        sf.guarded(requests.get, f"http://127.0.0.1:{port}/a")
    assert requests.get(f"http://127.0.0.1:{port}/b", timeout=3).text == "inside"
    assert urllib.request.urlopen(f"http://127.0.0.1:{port}/c", timeout=3).read() == b"inside"
    assert hits == ["/b", "/c"]


def test_collectors_stop_at_the_same_gate(local_server, monkeypatch):
    port, hits = local_server
    _resolve_to(monkeypatch, {"shop.example": ["127.0.0.1"]})
    monkeypatch.setenv("ADAPTER_DRY_RUN", "0")
    url = f"http://shop.example:{port}/p.jpg"
    from src.ai_listing import url_scraper
    from src.collectors import image_norm, universal_scraper
    from src.media import video_silent
    from src.seller_console import my_sources_store
    from src.seller_console.collectors import generic_og
    from src.services import coupang_image_check, image_reachability, image_translate_tencent
    monkeypatch.setattr(universal_scraper, "_DRY_RUN", False)
    assert universal_scraper._fetch_html(url) is None
    assert generic_og._fetch_html(url) is None
    assert url_scraper.head_check_url(url)["ok"] is False
    assert my_sources_store.probe_collectability(url)["status"] != "open"
    assert image_reachability.check_one(url)["ok"] is False
    assert image_translate_tencent.fetch_image(url)[0] == b""
    assert coupang_image_check.head_size(url).get("why")
    assert video_silent._download(url, "unused.bin")
    assert image_norm.fetch_image_bytes(url) is None
    assert hits == []


def test_more_readers_stop_at_the_same_gate(local_server, monkeypatch):
    port, hits = local_server
    _resolve_to(monkeypatch, {"shop.example": ["127.0.0.1"]})
    base = f"http://shop.example:{port}"
    from src.collectors import taobao_mtop
    from src.services import image_cdn_backfill, image_edit, ocr_tencent
    assert image_cdn_backfill.fetch_original("/a.png", base_url=base + "/p")[0] == b""
    assert taobao_mtop.item_id_from(base + "/x")[0] == ""
    assert image_edit._load_small(base + "/a.png") == (None, (0, 0))
    assert image_edit._head_ok(base + "/a.png") is False
    monkeypatch.setattr(ocr_tencent, "unopened", lambda: False)
    assert image_edit._ocr_version(base + "/a.png")["ok"] is False
    assert hits == []


def test_seller_typed_store_address_is_checked_too(local_server, monkeypatch):
    """마켓 연결의 사이트 주소는 셀러가 적는다 — 셀러 격리 안의 모든 연결이 같은 검사를 지난다."""
    port, hits = local_server
    monkeypatch.setenv("ADAPTER_DRY_RUN", "0")
    from src.seller_console import market_credentials as mc
    from src.seller_console.market_adapters.woocommerce_adapter import WooCommerceAdapter
    keys = {"WC_URL": f"http://127.0.0.1:{port}/x?", "WC_KEY": "ck_x", "WC_SECRET": "cs_x"}
    with mc.isolated_market_env(keys):
        got = WooCommerceAdapter().health_check()
        assert sf.active() is True
    assert got["status"] == "fail" and "inside" not in str(got) and hits == []
    assert sf.active() is False


def test_configured_proxy_still_works(local_server, monkeypatch):
    port, hits = local_server
    monkeypatch.setenv("HTTP_PROXY", f"http://127.0.0.1:{port}")
    monkeypatch.setenv("http_proxy", f"http://127.0.0.1:{port}")
    monkeypatch.setenv("NO_PROXY", "")
    monkeypatch.setenv("no_proxy", "")
    assert sf.guarded(requests.get, "http://shop.example/p", timeout=3).text == "inside"
    assert hits == ["http://shop.example/p"]


@pytest.mark.parametrize("host,yes", [
    ("taobao.com", True), ("item.taobao.com", True), ("world.taobao.com", True), ("detail.tmall.com", True), ("tmall.hk", True),
    ("e.tb.cn", True), ("m.tb.cn", True), ("taobao.attacker.example.com", False), ("tb.cn.example.com", False), ("nottaobao.com", False),
])
def test_taobao_family_is_matched_by_the_end_of_the_name(host, yes):
    from src.collectors.share_text import is_taobao_family
    assert is_taobao_family(f"https://{host}/x") is yes
