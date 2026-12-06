import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from assistant.config import Config
from assistant.context import dumps
from assistant.core import Agent
from assistant.store import Store


class ToolResultArchiveTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name)
        self.agent = Agent(Config(root=base/'work', state=base/'state', demo=True))
        self.addCleanup(self.agent.close)

    def test_model_can_retrieve_tail_in_same_turn_without_repeating_read(self):
        content = 'A'*20000 + ' TARGET_AUDIT_END=violet-42'
        self.agent.tools.files.write('big.txt', content)
        observed = []

        def complete(messages, tools):
            observed.append(messages)
            if len(observed) == 1:
                name, arguments, ident = 'read_file', {'path': 'big.txt'}, 'big_read'
            elif len(observed) == 2:
                preview = json.loads(messages[-1]['content'])
                self.assertTrue(preview['truncated'])
                self.assertEqual(preview['original_call_id'], 'big_read')
                self.assertNotIn('violet-42', messages[-1]['content'])
                # Recovery must use the persisted original, not a second file read.
                self.agent.tools.files.delete('big.txt')
                name, arguments, ident = 'history_tool_result', {'call_id': 'big_read', 'query': 'TARGET_AUDIT_END'}, 'lookup'
            else:
                found = json.loads(messages[-1]['content'])['result']
                self.assertTrue(found['found'])
                self.assertIn('violet-42', found['excerpt'])
                return {'role': 'assistant', 'content': 'violet-42'}
            return {'role': 'assistant', 'tool_calls': [{
                'id': ident, 'type': 'function',
                'function': {'name': name, 'arguments': dumps(arguments)}}]}

        with patch.object(self.agent.gateway, 'complete', side_effect=complete):
            self.assertEqual(self.agent.run('Найди маркер в big.txt'), 'violet-42')
        self.assertEqual(len(observed), 3)
        saved = self.agent.store.history('default')
        self.assertEqual([m['tool_call_id'] for m in saved if m['role'] == 'tool'], ['big_read', 'lookup'])

    def test_explicit_command_original_survives_compaction_and_restart(self):
        content = 'начало '*3000 + ' TARGET=violet-42'
        self.agent.tools.files.write('big.txt', content)
        original = self.agent.run_tool('read_file', {'path': 'big.txt'})
        message = next(m for m in self.agent.store.history('default') if m['role'] == 'tool')
        preview = json.loads(message['content'])
        self.assertEqual(preview['original_call_id'], message['tool_call_id'])
        self.assertLess(len(message['content'].encode()), 12000)
        self.agent.tools.files.delete('big.txt')
        self.agent.run_tool('list_tree', {})
        self.assertTrue(self.agent.compact_chat('default')['compacted'])
        reopened = Store(self.agent.store.path)
        found = reopened.historical_tool_result('default', message['tool_call_id'], query='TARGET')
        self.assertTrue(found['found'])
        self.assertIn('violet-42', found['excerpt'])
        with reopened.connect() as db:
            stored = db.execute('SELECT result FROM tool_results WHERE call_id=?', (message['tool_call_id'],)).fetchone()
        self.assertEqual(json.loads(stored[0]), original)

    def test_pages_reconstruct_original_with_unicode_and_escaped_characters(self):
        original = {'ok': True, 'result': ('Ё🙂\x00"\\\n'*3000) + 'КОНЕЦ'}
        self.agent.store.save_tool_result('default', 'unicode', original)
        offset, parts = 0, []
        while True:
            result = self.agent.tools.call('history_tool_result', {'call_id': 'unicode', 'offset': offset, 'limit': 2000})
            self.assertTrue(result['ok'], result)
            self.assertLess(len(dumps(result).encode()), 12000)
            page = result['result']
            self.assertEqual(page['offset'], offset)
            parts.append(page['content'])
            if not page['has_more']:
                self.assertIsNone(page['next_offset'])
                break
            self.assertGreater(page['next_offset'], offset)
            offset = page['next_offset']
        self.assertGreater(len(parts), 1)
        reconstructed = ''.join(parts)
        self.assertEqual(reconstructed, json.dumps(original, ensure_ascii=False))
        self.assertEqual(json.loads(reconstructed), original)
        self.assertEqual(len(reconstructed), page['total_chars'])
        eof = self.agent.store.historical_tool_result('default', 'unicode', offset=page['total_chars'])
        self.assertEqual(eof['content'], '')
        self.assertFalse(eof['has_more'])

    def test_original_is_saved_before_projection_and_is_not_tabularized(self):
        original = {'ok': True, 'result': {'offers': [{'title': 'A', 'price': 10}, {'title': 'B'}]}}
        with patch('assistant.core.model_tool_result', side_effect=RuntimeError('projection failed')):
            with self.assertRaises(RuntimeError):
                self.agent._tool_message('default', 'offers', 'products_search', original)
        self.assertEqual(self.agent.store.historical_tool_result('default', 'offers'), original)

    def test_approved_operation_also_preserves_full_result(self):
        original = {'content': 'x'*20000 + ' TARGET=approved'}
        self.agent.tools.add('archive_probe', {'type': 'object', 'properties': {}, 'additionalProperties': False}, lambda: original)
        proposal = self.agent.tools.call('archive_probe', {})
        ident = proposal['result']['approval_id']
        self.assertTrue(self.agent.resolve_approval(ident, 'default', True)['ok'])
        preview = json.loads(self.agent.store.history('default')[-1]['content'])
        self.assertEqual(preview['original_call_id'], 'approval_' + ident)
        found = self.agent.store.historical_tool_result('default', preview['original_call_id'], query='TARGET')
        self.assertIn('approved', found['excerpt'])

    def test_raw_results_are_session_scoped_and_survive_reused_call_ids(self):
        store = self.agent.store
        store.save_tool_result('default', 'same', {'version': 1})
        store.save_tool_result('default', 'same', {'version': 2})
        store.save_tool_result('other', 'same', {'private': 'other chat'})
        self.assertEqual(store.historical_tool_result('default', 'same'), {'version': 2})
        self.assertEqual(store.historical_tool_result('other', 'same'), {'private': 'other chat'})
        with self.assertRaises(ValueError):
            store.historical_tool_result('third', 'same', offset=0)
        with store.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM tool_results WHERE session='default'").fetchone()[0], 2)

    def test_pagination_validation(self):
        self.agent.store.save_tool_result('default', 'small', {'ok': True})
        for arguments in [{'offset': -1}, {'offset': True}, {'offset': 100000},
                          {'limit': 0}, {'limit': 2001}, {'limit': True},
                          {'query': 'ok', 'offset': 0}, {'query': ''}]:
            with self.subTest(arguments=arguments):
                result = self.agent.tools.call('history_tool_result', {'call_id': 'small', **arguments})
                self.assertFalse(result['ok'])


if __name__ == '__main__':
    unittest.main()
