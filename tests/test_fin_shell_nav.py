from urllib.parse import urlsplit

from src.seller_console.nav import GROUPS, tree


def links(*args, **kwargs):
    return [item for group in tree(*args, **kwargs) for item in group["items"]]


def test_each_path_has_a_single_open_group_and_active_link():
    for group in GROUPS:
        for entry in group["items"]:
            url = urlsplit(entry["href"])
            if url.fragment and not url.query:
                # 앵커는 서버에 전달되지 않아 같은 문서의 대표 메뉴가 켜진다.
                assert url.path == "/seller/sourcing"
                continue
            groups = tree(url.path, url.query, is_admin=not entry.get("public"), owner_ok=True, shared=True)
            active = [(g["open"], item["href"]) for g in groups for item in g["items"] if item["active"]]
            assert active == [(True, entry["href"])]


def test_access_flags_do_not_leak_to_phone_or_desktop():
    items = links(owner_ok=False, advanced=False, is_app=True)
    paths = {i["href"] for i in items}
    assert "/seller/orders" in paths and "/seller/manual-collect" in paths
    assert "/seller/usage" in paths                                              # 앱의 「요금제」는 결제 화면이 아니라 사용 한도 화면으로
    assert "/seller/billing" in {i["href"] for i in links(is_app=False)}
    assert not paths.intersection({"/seller/billing", "/seller/cs/inbox", "/seller/admin/coupang-sale",
                                   "/seller/pricing/rules", "/seller/sourcing/register-pipe"})
    paths = {i["href"] for i in links(owner_ok=False, advanced=True, shared=False)}
    assert "/seller/pricing/rules" in paths
    assert not paths.intersection({"/seller/cs/inbox", "/seller/sourcing/register-pipe", "/seller/api/status"})


def test_all_nav_destinations_have_get_routes():
    from src.order_webhook import app
    adapter = app.url_map.bind("localhost")
    for group in GROUPS:
        for item in group["items"]:
            adapter.match(urlsplit(item["href"]).path, method="GET")
