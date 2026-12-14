"""Single-attempt delivery with a validated Telegram receipt, without secret logs."""
import os

import requests


def send_checked(text):
    token = os.getenv('TELEGRAM_BOT_TOKEN', '').strip()
    chat = os.getenv('TELEGRAM_CHAT_ID', '').strip()
    if not token or not chat:
        raise RuntimeError('telegram_credentials_missing')
    try:
        response = requests.post(
            f'https://api.telegram.org/bot{token}/sendMessage',
            json={'chat_id': chat, 'text': text}, timeout=15, allow_redirects=False)
        if response.status_code != 200:
            raise ValueError
        payload = response.json()
        if not isinstance(payload, dict) or payload.get('ok') is not True:
            raise ValueError
        message = payload.get('result')
        if not isinstance(message, dict):
            raise ValueError
        message_id = message.get('message_id')
        if type(message_id) is not int or message_id <= 0:
            raise ValueError
        received_chat = message.get('chat', {})
        if not isinstance(received_chat, dict):
            raise ValueError
        if chat.startswith('@'):
            if str(received_chat.get('username', '')).casefold() != chat[1:].casefold():
                raise ValueError
        elif str(received_chat.get('id')) != chat:
            raise ValueError
    except Exception:
        # Transport exceptions include the bot token in their URL. Never propagate
        # them, response bodies, chat IDs, or message text into workflow logs.
        # A timeout may follow acceptance: do not automatically repeat the send.
        raise RuntimeError('telegram_delivery_unconfirmed_no_retry') from None
    return {'status': 'accepted', 'message_id': message_id}
