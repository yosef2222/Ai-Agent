import json
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from assistant.config import Config
from assistant.gateway import Gateway
from assistant.store import Store
from assistant.telemetry import Telemetry


class BudgetConcurrencyTests(unittest.TestCase):
    def test_two_gateway_instances_cannot_spend_the_same_remaining_budget(self):
        received = []
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_POST(self):
                self.rfile.read(int(self.headers['Content-Length']))
                received.append(1)
                time.sleep(.15)
                body = json.dumps({'choices': [{'message': {'role': 'assistant', 'content': 'ok'}}],
                    'usage': {'prompt_tokens': 100, 'completion_tokens': 1}}).encode()
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                config = Config(root=root/'work', state=root/'state', budget=.0002, output_tokens=1,
                    gateway_url=f'http://127.0.0.1:{server.server_port}/v1')
                store = Store(config.state/'agent.sqlite3')
                telemetry = Telemetry(config.state)
                gateways = [Gateway(config, store, telemetry), Gateway(config, store, telemetry)]
                def call(gateway):
                    try:
                        gateway.complete([{'role': 'user', 'content': 'ping'}])
                        return 'done'
                    except RuntimeError:
                        return 'budget_exhausted'
                with ThreadPoolExecutor(max_workers=2) as pool:
                    results = list(pool.map(call, gateways))
                self.assertCountEqual(results, ['done', 'budget_exhausted'])
                self.assertEqual(len(received), 1)
                self.assertLessEqual(store.spend(), config.budget)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == '__main__':
    unittest.main()
