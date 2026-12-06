import io
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from assistant import telegram
from assistant.server import Service
from assistant.store import Store


def update(text='Привет', owner=42, kind='private', ident=1):
    return {'update_id': ident, 'message': {'text': text, 'from': {'id': owner},
            'chat': {'id': owner, 'type': kind}}}


class TelegramTests(unittest.TestCase):
    def test_owner_private_only_and_shared_queue(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp)/'db')
            service = Service(SimpleNamespace(store=store))
            service.accept_telegram_update(update(owner=99), '42')
            service.accept_telegram_update(update(kind='group'), '42')
            self.assertEqual(store.rows('tasks'), [])
            service.accept_telegram_update(update('/start'), '42')
            self.assertEqual(len(store.rows('notifications')), 1)
            self.assertEqual(store.rows('tasks'), [])
            service.accept_telegram_update(update('Проверь календарь'), '42')
            task = store.rows('tasks')[0]
            self.assertEqual((task['session'], task['channel']), ('default', 'telegram:42'))

    def test_pairing_requires_exact_nonce_and_saves_offset(self):
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()), \
                patch('assistant.telegram.getpass.getpass', return_value='123:fake_secret'), \
                patch('assistant.telegram.secrets.token_urlsafe', return_value='challenge'), \
                patch('assistant.telegram.save_env') as save, \
                patch('assistant.telegram.request', side_effect=[{'username': 'my_bot'}, {'url': ''},
                    [update('/start', owner=99), update('/start challenge', kind='group', ident=2)],
                    [update('/start challenge', ident=3)]]) as request:
            state = Path(tmp)/'state'
            telegram.configure(SimpleNamespace(state=state))
            self.assertEqual(save.call_args.args[0]['TELEGRAM_OWNER_ID'], '42')
            self.assertEqual((state/'telegram-offset').read_text(), '4')
            self.assertEqual(request.call_args.args[1], 'getUpdates')

    def test_existing_webhook_is_preserved(self):
        with redirect_stdout(io.StringIO()), \
                patch('assistant.telegram.getpass.getpass', return_value='123:fake_secret'), \
                patch('assistant.telegram.save_env') as save, \
                patch('assistant.telegram.request', side_effect=[{'username': 'my_bot'}, {'url': 'https://example.test'}]) as request:
            with self.assertRaisesRegex(RuntimeError, 'webhook'):
                telegram.configure(SimpleNamespace())
            save.assert_not_called()
            self.assertEqual(request.call_count, 2)

    def test_http_errors_do_not_disclose_token(self):
        secret = '123:fake_secret'
        error = urllib.error.HTTPError('https://api.telegram.org/bot'+secret+'/getMe', 401, 'Unauthorized', {}, None)
        with patch('assistant.telegram.safe_open', side_effect=error):
            with self.assertRaises(RuntimeError) as raised:
                telegram.request(secret, 'getMe')
        self.assertNotIn(secret, str(raised.exception))


if __name__ == '__main__':
    unittest.main()
