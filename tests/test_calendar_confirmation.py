import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from assistant.store import Store
from assistant.config import Config
from assistant.tools import Tools
from assistant.telemetry import Telemetry
from assistant.calendar_confirmation import prepare, deliver, handle


class CalendarConfirmationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.store = Store(root/'db')
        self.tools = Tools(Config(root=root/'work', state=root), self.store, Telemetry(root))
        self.tools.channel = 'telegram:42'
        self.event = self.tools.calendar_add('Сдача', '2026-12-10T10:00+07:00', '2026-12-10T18:00+07:00')['id']
        self.call = Mock(return_value={'message_id': 123})
        deliver(self.store, '42', self.call)

    def query(self, action='yes', owner=42, mid=123):
        return {'id': 'callback', 'from': {'id': owner}, 'data': 'cal:'+action+':'+self.event,
                'message': {'message_id': mid, 'chat': {'id': owner, 'type': 'private'}}}

    def status(self):
        with self.store.connect() as db:
            return db.execute('SELECT status FROM calendar_confirmations').fetchone()[0]

    def test_creation_has_button_but_model_cannot_sync(self):
        keyboard = self.call.call_args.args[1]['reply_markup']['inline_keyboard'][0]
        self.assertEqual(keyboard[0]['callback_data'], 'cal:yes:'+self.event)
        self.assertEqual(keyboard[0]['text'], 'Подтвердить')
        with patch('assistant.integrations.personal_calendar_push') as push:
            self.assertTrue(self.tools.calendar_remote_push(self.event)['confirmation_required'])
            push.assert_not_called()
        self.call.reset_mock()
        deliver(self.store, '42', self.call)
        self.call.assert_not_called()

    def test_owner_confirmation_and_repeat_only_one_upload(self):
        with patch('assistant.integrations.personal_calendar_push') as push:
            handle(self.store, self.query(owner=99), '42', self.call)
            handle(self.store, self.query(mid=999), '42', self.call)
            push.assert_not_called()
            handle(self.store, self.query(), '42', self.call)
            handle(self.store, self.query(), '42', self.call)
            push.assert_called_once()
            self.assertEqual(push.call_args.args[0]['title'], 'Сдача')
        self.assertEqual(self.status(), 'synced')

    def test_cancel_does_not_upload_even_after_later_yes(self):
        with patch('assistant.integrations.personal_calendar_push') as push:
            handle(self.store, self.query('no'), '42', self.call)
            handle(self.store, self.query(), '42', self.call)
            push.assert_not_called()
        self.assertEqual(self.status(), 'cancelled')
        self.assertEqual(len(self.store.rows('calendar')), 1)

    def test_failed_upload_can_retry_after_reopening_store(self):
        with patch('assistant.integrations.personal_calendar_push', side_effect=RuntimeError('offline')):
            handle(self.store, self.query(), '42', self.call)
        self.assertEqual(self.status(), 'pending')
        reopened = Store(self.store.path)
        with patch('assistant.integrations.personal_calendar_push') as push:
            handle(reopened, self.query(), '42', self.call)
            push.assert_called_once()
        self.assertEqual(self.status(), 'synced')
