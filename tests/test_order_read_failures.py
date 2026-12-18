"""Failed reads must not become successful empty or partial synchronizations."""
from unittest.mock import MagicMock

import pytest

from src.seller_console.orders.sync_service import OrderSyncService


def service(adapter):
    svc = OrderSyncService.__new__(OrderSyncService)
    svc.viewer = None
    svc.adapters = {adapter.marketplace: adapter}
    svc.sheets = MagicMock()
    return svc


@pytest.mark.parametrize('payload', [{}, {'data': {}}, {'data': {'contents': None}}])
def test_smartstore_bad_response_never_saved(monkeypatch, payload):
    from src.seller_console.market_adapters import smartstore_adapter as mod
    monkeypatch.setattr(mod, '_api_active', lambda: True)
    monkeypatch.setattr(mod, '_dry_run', lambda: False)
    monkeypatch.setattr(mod, '_get_access_token', lambda: 'test')
    response = MagicMock()
    response.json.return_value = payload
    monkeypatch.setattr(mod, 'relay_request', lambda *a, **kw: response)
    svc = service(mod.SmartStoreAdapter())
    assert svc.sync_one('smartstore')['status'] == 'fail'
    svc.sheets.bulk_upsert.assert_not_called()


def test_smartstore_auth_failure_never_saved(monkeypatch):
    from src.seller_console.market_adapters import smartstore_adapter as mod
    monkeypatch.setattr(mod, '_api_active', lambda: True)
    monkeypatch.setattr(mod, '_dry_run', lambda: False)
    monkeypatch.setattr(mod, '_get_access_token', lambda: None)
    network = MagicMock()
    monkeypatch.setattr(mod, 'relay_request', network)
    svc = service(mod.SmartStoreAdapter())
    assert svc.sync_one('smartstore')['status'] == 'fail'
    network.assert_not_called()
    svc.sheets.bulk_upsert.assert_not_called()


def test_eleven_malformed_xml_fails():
    from src.seller_console.market_adapters.eleven_adapter import ElevenAdapter
    with pytest.raises(RuntimeError):
        ElevenAdapter()._parse_orders_xml('<OrderList>')


@pytest.mark.parametrize('failure', ['http', 'graphql', 'cursor', 'shape'])
def test_shopify_second_page_failure_never_saves_first_page(monkeypatch, failure):
    from src.seller_console.market_adapters import shopify_adapter as mod
    monkeypatch.setattr(mod, '_dry_run', lambda: False)
    adapter = mod.ShopifyAdapter()
    monkeypatch.setattr(adapter, '_orders_configured', lambda: True)
    monkeypatch.setattr(adapter, '_shopify_order_to_unified', lambda node: node)
    first = {'data': {'orders': {'edges': [{'node': {'id': 'first'}}],
             'pageInfo': {'hasNextPage': True, 'endCursor': 'cursor'}}}}
    second = {'graphql': {'errors': [{'message': 'denied'}]},
              'cursor': first, 'shape': {}}.get(failure, {})
    responses = []
    for status, body in [(200, first), (503 if failure == 'http' else 200, second)]:
        response = MagicMock(status_code=status)
        response.json.return_value = body
        responses.append(response)
    market = MagicMock()
    market.graphql.side_effect = responses
    monkeypatch.setattr(adapter, '_market', lambda: market)
    svc = service(adapter)
    assert svc.sync_one('shopify')['status'] == 'fail'
    assert market.graphql.call_count == 2
    svc.sheets.bulk_upsert.assert_not_called()


def test_woo_http_failure_never_saved(monkeypatch):
    from src.seller_console.market_adapters import woocommerce_adapter as mod
    import requests
    monkeypatch.setattr(mod, '_api_active', lambda: True)
    monkeypatch.setattr(mod, '_dry_run', lambda: False)
    network = MagicMock(side_effect=requests.Timeout('private upstream details'))
    monkeypatch.setattr(requests, 'get', network)
    svc = service(mod.WooCommerceAdapter())
    result = svc.sync_one('woocommerce')
    assert result['status'] == 'fail'
    assert 'private upstream' not in result['error']
    svc.sheets.bulk_upsert.assert_not_called()
