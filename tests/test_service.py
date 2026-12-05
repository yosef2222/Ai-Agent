import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch
from assistant import integrations


class ServiceTests(unittest.TestCase):
    def test_caldav_read_and_push(self):
        xml = '<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><d:response><c:calendar-data>BEGIN:VCALENDAR\nBEGIN:VEVENT\nSUMMARY:Семинар\nEND:VEVENT\nEND:VCALENDAR</c:calendar-data></d:response></d:multistatus>'
        with patch('assistant.integrations.caldav_request', return_value=xml) as request:
            self.assertEqual(integrations.personal_calendar_read()[0]['SUMMARY'], 'Семинар')
            self.assertEqual(request.call_args.args[0], 'REPORT')
        event = {'id': '123', 'title': 'Тест', 'start': '2027-01-03T10:00+07:00', 'end': '2027-01-03T11:00+07:00', 'description': ''}
        with patch('assistant.integrations.caldav_request', return_value='') as request:
            self.assertTrue(integrations.personal_calendar_push(event)['uploaded'])
            self.assertEqual(request.call_args.args[:2], ('PUT', '123.ics'))
            self.assertIn(b'BEGIN:VEVENT', request.call_args.args[2])

    def test_web_cli_queue_auth_and_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Select an ephemeral free port, then bind it in the server subprocess.
            with socket.socket() as sock:
                sock.bind(('127.0.0.1', 0))
                port = sock.getsockname()[1]
            env = {**os.environ, 'AGENT_STATE': str(Path(tmp)/'state'),
                   'AGENT_WORKSPACE': str(Path(tmp)/'workspace'), 'AGENT_API_TOKEN': 'test-token',
                   'OTEL_EXPORTER_OTLP_TRACES_ENDPOINT': '', 'TELEGRAM_BOT_TOKEN': ''}
            base = f'http://127.0.0.1:{port}'
            def request(path, data=None, token='test-token', extra=None):
                headers = {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json', **(extra or {})}
                req = urllib.request.Request(base + path, json.dumps(data).encode() if data is not None else None, headers)
                with urllib.request.urlopen(req, timeout=5) as response:
                    return json.load(response)
            def start():
                proc = subprocess.Popen([sys.executable, '-m', 'assistant', '--demo', 'serve', '--port', str(port)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
                for _ in range(60):
                    if proc.poll() is not None:
                        raise RuntimeError(proc.stderr.read().decode())
                    try:
                        request('/api/state')
                        return proc
                    except (OSError, urllib.error.URLError):
                        time.sleep(.05)
                proc.terminate()
                proc.wait(timeout=5)
                raise TimeoutError('Backend startup')
            proc = start()
            try:
                with self.assertRaises(urllib.error.HTTPError) as error:
                    request('/api/state', token='wrong')
                self.assertEqual(error.exception.code, 401)
                with self.assertRaises(urllib.error.HTTPError):
                    request('/api/tasks', {'prompt': 'test'}, extra={'Origin': 'http://evil.example'})
                task = request('/api/tasks', {'prompt': 'Запомни: Python — язык проекта'})
                for _ in range(80):
                    result = request('/api/tasks/' + task['id'])
                    if result['status'] in {'done', 'failed'}:
                        break
                    time.sleep(.05)
                self.assertEqual(result['status'], 'done', result['result'])
                cli = subprocess.run([sys.executable, '-m', 'assistant', 'chat', '--url', base, 'Вспомни Python'], env=env, capture_output=True, text=True, timeout=15)
                self.assertEqual(cli.returncode, 0, cli.stderr)
                self.assertIn('язык проекта', cli.stdout)
                state = request('/api/state')
                self.assertEqual(sum(m['role'] == 'user' for m in state['history']), 2)
                self.assertGreater(state['totals']['calls'], 0)
                a=request('/api/chats',{'title':'Учёба'})
                b=request('/api/chats',{'title':'Личное'})
                request('/api/chats/'+a['id'],{'title':'Моя учёба'})
                queued=request('/api/tasks',{'prompt':'Запомни: маркер только чата A','session':a['id']})
                for _ in range(80):
                    result=request('/api/tasks/'+queued['id'])
                    if result['status'] in {'done','failed'}:break
                    time.sleep(.05)
                self.assertEqual(result['status'],'done')
                astate=request('/api/state?session='+a['id'])
                bstate=request('/api/state?session='+b['id'])
                self.assertEqual(astate['chat']['title'],'Моя учёба')
                self.assertEqual(len(astate['tasks']),1)
                self.assertEqual(bstate['history'],[])
                self.assertEqual(bstate['tasks'],[])
                self.assertEqual(len(request('/api/state')['history']),len(state['history']))
                self.assertTrue(all('api_key' not in m for m in astate['models']))
            finally:
                proc.terminate()
                proc.wait(timeout=5)
                proc.stderr.close()
            # A fresh process must expose the same completed session and queue.
            proc = start()
            try:
                self.assertEqual(len(request('/api/state')['tasks']), 2)
                self.assertEqual(request('/api/state?session='+a['id'])['chat']['title'],'Моя учёба')
            finally:
                proc.terminate()
                proc.wait(timeout=5)
                proc.stderr.close()


if __name__ == '__main__':
    unittest.main()
