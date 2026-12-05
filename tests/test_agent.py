import datetime as dt
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from assistant.config import Config
from assistant.core import Agent
from assistant.files import Files
from assistant.gateway import Gateway, estimate
from assistant.integrations import calendar_ics, parse_ics, github, search_web
from assistant.mcp import MCPClient
from assistant.sandbox import Sandbox
from assistant.store import Store
from assistant.telemetry import Telemetry


class LabTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.config = Config(root=base/'workspace', state=base/'state', demo=True)
        self.agent = Agent(self.config)

    def tearDown(self):
        self.agent.close()
        self.tmp.cleanup()

    def test_native_tool_loop_and_cross_channel_history(self):
        # This checks shared protocol history; compaction has its own small-window test.
        self.config.context_tokens = 32000
        answer = self.agent.run('/tool write_file {"path":"notes.txt","content":"план"}', channel='web')
        self.assertTrue(json.loads(answer.split('\n', 1)[1])['ok'])
        self.assertEqual(self.agent.tools.files.read('notes.txt'), 'план')
        self.agent.run('/tool read_file {"path":"notes.txt"}', channel='cli')
        history = self.agent.store.history('default')
        self.assertEqual(sum(m['role'] == 'user' for m in history), 2)
        for i, message in enumerate(history):
            if message.get('tool_calls'):
                self.assertEqual(history[i+1]['tool_call_id'], message['tool_calls'][0]['id'])

    def test_large_recalled_memory_does_not_exhaust_context(self):
        from unittest.mock import patch
        self.config.context_tokens = 24000
        huge = [{'text': 'Длинная архивная память ' * 20000, 'score': 1}]
        with patch.object(self.agent.store, 'recall', return_value=huge):
            answer = self.agent.run('/tool list_tree {"path":"."}')
        self.assertIn('Демонстрационный результат', answer)

    def test_path_escape_and_symlink(self):
        files = self.agent.tools.files
        for path in ('../secret', '/etc/passwd'):
            with self.assertRaises(PermissionError):
                files.read(path)
        (self.config.root/'escape').symlink_to(self.config.state, target_is_directory=True)
        with self.assertRaises(PermissionError):
            files.write('escape/secret', 'bad')

    def test_instructions_skills_and_exact_edit(self):
        f = self.agent.tools.files
        f.write('AGENTS.md', 'root')
        f.write('sub/AGENTS.md', 'nested')
        f.write('sub/data', 'one two')
        text = f.instructions('sub/data')
        self.assertLess(text.index('root'), text.index('nested'))
        f.write('.skills/test/SKILL.md', '---\nname: test\ndescription: example\n---\nDo it')
        self.assertEqual(f.skills()[0]['name'], 'test')
        with self.assertRaises(ValueError):
            f.edit('sub/data', 'missing', 'new')
        f.edit('sub/data', 'one', 'three')
        self.assertEqual(f.read('sub/data'), 'three two')

    def test_vector_and_keyword_memory_persist(self):
        self.agent.store.remember('Любимый язык владельца — Python')
        found = self.agent.store.recall('Python язык')
        self.assertIn('Python', found[0]['text'])
        other = Store(self.config.state/'agent.sqlite3')
        self.assertTrue(other.recall('Python'))

    def test_atomic_queue_claim(self):
        store = self.agent.store
        for i in range(20):
            store.enqueue('default', str(i))
        claimed = []
        def consume():
            while (task := store.claim()):
                claimed.append(task['id'])
        threads = [threading.Thread(target=consume) for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(claimed), 20)
        self.assertEqual(len(set(claimed)), 20)

    def test_durable_recurring_reminders_do_not_duplicate(self):
        store = self.agent.store
        with store.connect() as db:
            db.execute('INSERT INTO reminders VALUES (?,?,?,?,?,?,1)', ('r', 'Учёба', 100, 60, 'default', 'web'))
        store.notify_due(221)
        store.notify_due(221)
        self.assertEqual(len(store.rows('notifications')), 1)
        self.assertEqual(store.rows('reminders')[0]['due'], 280)
        store.notify_due(280)
        self.assertEqual(len(store.rows('notifications')), 2)

    def test_ics_roundtrip_and_timezone(self):
        tools = self.agent.tools
        tools.calendar_add('Тест, проверка', '2027-01-03T10:00', '2027-01-03T11:00')
        value = calendar_ics(self.agent.store.rows('calendar'))
        self.assertIn('DTSTART:20270103T030000Z', value)
        self.assertEqual(parse_ics(value)[0]['SUMMARY'], 'Тест, проверка')
        self.assertEqual(parse_ics('BEGIN:VEVENT\nSUMMARY:длинная\n строка\nEND:VEVENT')[0]['SUMMARY'], 'длиннаястрока')
        with self.assertRaises(ValueError):
            tools.calendar_add('bad', '2027-01-03T11:00', '2027-01-03T10:00')

    def test_tool_validation(self):
        result = self.agent.tools.call('write_file', {'path': '../escape', 'content': 'bad'})
        self.assertFalse(result['ok'])
        self.assertFalse(self.agent.tools.call('list_tree', {'depth': 'bad'})['ok'])
        self.assertFalse(self.agent.tools.call('shell', {'command': 'ls', 'shell': 'bash'})['ok'])
        self.assertFalse(self.agent.tools.call('missing', {})['ok'])

    def test_compaction_preserves_complete_last_turn_and_archives(self):
        self.config.context_tokens = 14000
        history = []
        for i in range(8):
            history += [{'role': 'user', 'content': 'x'*1400}, {'role': 'assistant', 'content': 'y'*400}]
        history += [{'role': 'user', 'content': 'Текущая задача'}]
        result = self.agent.compact([{'role': 'system', 'content': 'rules'}, *history], self.agent.tools.definitions())
        self.assertLess(estimate(result), estimate(history))
        self.assertEqual(result[-1]['content'], 'Текущая задача')
        self.assertIn('Сводка', result[1]['content'])
        self.assertTrue(any(r['purpose'] == 'compaction' for r in self.agent.store.rows('usage')))

    def test_mcp_handshake_discovery_and_call(self):
        # Trusted local fixture in test only. Runtime always wraps MCP in Docker.
        client = MCPClient([sys.executable, str(Path(__file__).parents[1]/'examples/mcp_server.py')])
        try:
            self.assertEqual(client.tools()[0]['name'], 'echo')
            self.assertEqual(client.call('echo', {'text': 'MCP работает'})['content'][0]['text'], 'MCP работает')
        finally:
            client.close()

    def test_sandbox_has_no_host_fallback(self):
        with patch('assistant.sandbox.subprocess.run') as run:
            run.return_value.returncode = 0
            self.agent.tools.sandbox.run('echo ok', shell='pwsh')
            args = run.call_args.args[0]
            self.assertIn('--network=none', args)
            self.assertIn('--read-only', args)
            self.assertIn('--cap-drop=ALL', args)
            self.assertIn('pwsh', args)
            self.assertNotIn('/var/run/docker.sock', ' '.join(args))
        with patch('assistant.sandbox.subprocess.run', side_effect=FileNotFoundError):
            with self.assertRaises(RuntimeError):
                self.agent.tools.sandbox.run('echo ok')

    def test_gateway_native_payload_usage_and_budget(self):
        captured = []
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_POST(self):
                captured.append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
                body = json.dumps({'choices': [{'message': {'role': 'assistant', 'content': 'готово'}}],
                    'usage': {'prompt_tokens': 100, 'completion_tokens': 20}}).encode()
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            self.config.demo = False
            self.config.gateway_url = 'http://127.0.0.1:' + str(server.server_port) + '/v1'
            answer = self.agent.gateway.complete([{'role': 'user', 'content': 'hi'}], self.agent.tools.definitions())
            self.assertEqual(answer['content'], 'готово')
            self.assertIn('tools', captured[0])
            self.assertAlmostEqual(self.agent.store.spend(), .00018)
            self.config.budget = .00001
            with self.assertRaises(RuntimeError):
                self.agent.gateway.complete([{'role': 'user', 'content': 'hi'}])
            self.assertEqual(len(captured), 1)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_trace_parent_child(self):
        self.agent.run('покажи файлы')
        records = [json.loads(s) for s in (self.config.state/'traces.jsonl').read_text().splitlines()]
        spans = [r for r in records if r['event'] == 'span']
        root = next(r for r in spans if r['name'] == 'agent.turn')
        self.assertTrue(any(r['parent_id'] == root['span_id'] and r['name'] == 'tool' for r in spans))
        self.assertEqual(len({r['trace_id'] for r in spans}), 1)

    def test_integration_adapters_with_fixture_responses(self):
        with patch.dict(os.environ, {'BRAVE_SEARCH_API_KEY': 'fixture'}), patch('assistant.integrations.fetch', return_value=json.dumps({'web': {'results': [{'title': 'Python', 'url': 'https://python.org', 'description': 'Docs'}]}})):
            self.assertEqual(search_web('Python')[0]['url'], 'https://python.org')
        with patch('assistant.integrations.fetch', return_value=json.dumps([{'number': 1, 'title': 'Bug'}])):
            self.assertEqual(github('owner/repo')[0]['number'], 1)
        with self.assertRaises(ValueError):
            github('../bad')


if __name__ == '__main__':
    unittest.main()
