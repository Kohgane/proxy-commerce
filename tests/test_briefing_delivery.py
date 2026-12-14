import os
import sys
import unittest
from unittest.mock import Mock, patch

from src.utils.telegram_receipt import send_checked


class DeliveryTests(unittest.TestCase):
    def call(self, payload=None, status=200, error=None, chat='-123'):
        response = Mock(status_code=status)
        response.json.return_value = payload
        with patch.dict(os.environ, TELEGRAM_BOT_TOKEN='private-test-token', TELEGRAM_CHAT_ID=chat), \
                patch('src.utils.telegram_receipt.requests.post', return_value=response, side_effect=error) as post:
            try:
                return send_checked('private report')
            finally:
                self.assertEqual(post.call_count, 1)
                self.assertFalse(post.call_args.kwargs['allow_redirects'])

    def test_accepts_receipt_for_requested_numeric_chat(self):
        result = self.call({'ok': True, 'result': {'message_id': 25, 'chat': {'id': -123}}})
        self.assertEqual(result, {'status': 'accepted', 'message_id': 25})
        self.assertNotIn('chat', result)

    def test_public_channel_username_receipt(self):
        self.assertEqual(self.call({'ok': True, 'result': {'message_id': 25,
                         'chat': {'id': -123, 'username': 'Example'}}}, chat='@example')['message_id'], 25)

    def test_http_and_api_failures_or_missing_receipt_never_succeed(self):
        cases = [(200, {'ok': False}), (429, {'ok': False}), (302, {}),
                 (200, {'ok': True}), (200, {'ok': 1, 'result': {}}),
                 (200, {'ok': True, 'result': {'message_id': True, 'chat': {'id': -123}}}),
                 (200, {'ok': True, 'result': {'message_id': 1, 'chat': {'id': -456}}}),
                 (200, ['malformed'])]
        for status, payload in cases:
            with self.subTest(status=status, payload=payload), self.assertRaisesRegex(RuntimeError, 'unconfirmed_no_retry'):
                self.call(payload, status=status)

    def test_timeout_does_not_expose_token_or_retry(self):
        with self.assertRaisesRegex(RuntimeError, '^telegram_delivery_unconfirmed_no_retry$'):
            self.call(error=TimeoutError('https://api.telegram.org/botprivate-test-token/sendMessage'))

    def test_missing_credentials_do_not_send(self):
        with patch.dict(os.environ, TELEGRAM_BOT_TOKEN='', TELEGRAM_CHAT_ID=''), \
                patch('src.utils.telegram_receipt.requests.post') as post:
            with self.assertRaisesRegex(RuntimeError, 'credentials_missing'):
                send_checked('report')
            post.assert_not_called()

    def test_cli_failure_propagates_and_disabled_mode_never_sends(self):
        from src.dashboard import cli
        unavailable = dict.fromkeys(('src.fx.provider', 'src.fx.history', 'src.analytics.pricing'))
        with patch.dict(sys.modules, unavailable), \
                patch('src.dashboard.coupang_briefing.collect_briefing', return_value={'date': '2026-12-13', 'coupang_accounts': {}}), \
                patch('src.utils.telegram_receipt.send_checked', side_effect=RuntimeError('telegram_delivery_unconfirmed_no_retry')) as send, \
                patch.dict(os.environ, TELEGRAM_ENABLED='1'):
            with self.assertRaisesRegex(RuntimeError, 'unconfirmed_no_retry'):
                cli.main(['--action', 'morning-briefing'])
            send.assert_called_once()
            send.reset_mock()
            with patch.dict(os.environ, TELEGRAM_ENABLED='0'), patch('builtins.print'):
                cli.main(['--action', 'morning-briefing'])
            send.assert_not_called()
