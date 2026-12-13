from copy import deepcopy
from datetime import date, datetime, timezone
from urllib.parse import parse_qs, urlsplit

import pytest

from src.dashboard import coupang_briefing as B
from src.dashboard.daily_summary import format_morning_briefing


def order(oid=10, box=100, amount=24000, ordered="2026-12-12T01:00:00+09:00"):
    return {"orderId": oid, "shipmentBoxId": box, "orderedAt": ordered,
            "orderItems": [{"vendorItemId": 123, "shippingCount": 2,
                            "orderPrice": {"currencyCode": "KRW", "units": amount, "nanos": 0}}]}


class API:
    access_key, secret_key, vendor_id = "access", "secret", "A123"

    def __init__(self, pages=None):
        self.pages, self.calls = pages or {}, []

    def _api_request(self, method, url, **kwargs):
        assert method == "GET" and kwargs == {"max_attempts": 1}
        query = parse_qs(urlsplit(url).query)
        assert query["createdAtFrom"] == ["2026-12-12+09:00"]
        assert query["createdAtTo"] == ["2026-12-13+09:00"]
        self.calls.append((query["status"][0], query.get("nextToken", [""])[0]))
        return deepcopy(self.pages.get(self.calls[-1], {"code": 200, "data": [], "nextToken": ""}))


def test_paging_split_shipments_dedup_and_amount_not_multiplied():
    row = order()
    api = API({("ACCEPT", ""): {"code": 200, "data": [row], "nextToken": "page2"},
               ("ACCEPT", "page2"): {"code": 200, "data": [order(box=101, amount=9000)], "nextToken": ""},
               ("INSTRUCT", ""): {"code": 200, "data": [row, order(oid=11, box=102, amount=5000)], "nextToken": ""}})
    result = B.account_totals("gogane", date(2026, 12, 12), uploader_factory=lambda _: api)
    assert result == {"status": "ok", "orders": 2, "order_amount_krw": 38000}
    assert len(api.calls) == 7


def test_korean_day_default_and_utc_order_boundary():
    assert str(B.report_date(now=datetime(2026, 12, 12, 23, tzinfo=timezone.utc))) == "2026-12-12"
    api = API({("ACCEPT", ""): {"code": 200, "data": [order(ordered="2026-12-11T15:00:00Z"),
                      order(oid=11, box=101, ordered="2026-12-12T15:00:00Z")], "nextToken": ""}})
    result = B.account_totals("gogane", date(2026, 12, 12), uploader_factory=lambda _: api)
    assert result["orders"] == 1


@pytest.mark.parametrize("response", [
    {"code": 500, "data": []}, {"error": "credential-secret", "data": []},
    {"code": 200, "data": {}}, {"code": 200, "data": [], "nextToken": "more"},
    {"code": 200, "data": [order()], "nextToken": 42},
])
def test_failure_never_zero_and_account_isolation(response):
    result = B.collect_briefing("2026-12-12", uploader_factory=lambda a:
                               API({("ACCEPT", ""): response}) if a == "gogane" else API())
    assert result["coupang_accounts"]["gogane"]["orders"] is None
    assert result["coupang_accounts"]["woojoo"]["orders"] == 0
    msg = format_morning_briefing(result)
    assert "고가네: 조회 실패" in msg and "우주대행: 0건" in msg
    assert "credential-secret" not in msg and "평균 마진: 0" not in msg
    assert "2026-12-12 (한국 시간)" in msg and "집계 미연결" in msg


@pytest.mark.parametrize("change", [
    lambda r: r["orderItems"][0]["orderPrice"].update(currencyCode="USD"),
    lambda r: r["orderItems"][0]["orderPrice"].update(units=True),
    lambda r: r["orderItems"][0]["orderPrice"].update(nanos=1),
    lambda r: r.update(orderItems=[]),
    lambda r: r.update(shipmentBoxId=None),
])
def test_malformed_financial_data_rejected(change):
    row = order()
    change(row)
    api = API({("ACCEPT", ""): {"code": 200, "data": [row]}})
    with pytest.raises((ValueError, KeyError)):
        B.account_totals("gogane", date(2026, 12, 12), uploader_factory=lambda _: api)


def test_changed_duplicate_and_token_cycle_rejected():
    for pages in [
        {("ACCEPT", ""): {"code": 200, "data": [order(), order(amount=999)]}},
        {("ACCEPT", ""): {"code": 200, "data": [order()], "nextToken": "x"},
         ("ACCEPT", "x"): {"code": 200, "data": [order()], "nextToken": "x"}},
    ]:
        with pytest.raises(ValueError):
            B.account_totals("gogane", date(2026, 12, 12), uploader_factory=lambda _: API(pages))


def test_report_does_not_return_customer_or_order_identifiers():
    row = order()
    row["receiver"] = {"name": "private customer"}
    api = API({("ACCEPT", ""): {"code": 200, "data": [row]}})
    result = B.collect_briefing("2026-12-12", uploader_factory=lambda _: api)
    assert "receiver" not in str(result) and "orderId" not in str(result)


def test_cli_uses_readonly_report_and_can_disable_sending(monkeypatch, capsys):
    import sys
    from src.dashboard import cli
    for module in ('src.fx.provider', 'src.fx.history', 'src.analytics.pricing'):
        monkeypatch.setitem(sys.modules, module, None)
    monkeypatch.setenv("TELEGRAM_ENABLED", "0")
    monkeypatch.setattr(B, "collect_briefing", lambda value: {"date": value, "coupang_accounts": {}})
    monkeypatch.setattr("src.utils.telegram.send_tele", lambda *_: pytest.fail("must not send"))
    cli.main(["--action", "morning-briefing", "--date", "2026-12-12"])
    assert "고가네: 조회 실패" in capsys.readouterr().out
