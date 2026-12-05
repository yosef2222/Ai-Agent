import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from assistant.config import Config
from assistant.readiness import check
from assistant.runtime import single_instance
from assistant.setup_api import save_env
from assistant.store import Store


class RuntimeTests(unittest.TestCase):
    def test_database_reader_does_not_interrupt_running_task(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'agent.sqlite3'
            writer = Store(path)
            ident = writer.enqueue('default', 'Side effect')
            writer.claim()
            reader = Store(path)
            self.assertEqual(reader.rows('tasks')[0]['status'], 'running')
            reader.recover_interrupted()
            self.assertEqual(writer.rows('tasks')[0]['status'], 'failed')
            self.assertEqual(writer.rows('tasks')[0]['id'], ident)

    def test_second_backend_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            command = [sys.executable, '-c', 'from pathlib import Path; from assistant.runtime import single_instance; import sys;\nwith single_instance(Path(sys.argv[1])): pass', tmp]
            with single_instance(state):
                result = subprocess.run(command, capture_output=True, text=True, timeout=5)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('Backend уже', result.stderr)
            self.assertEqual(subprocess.run(command, capture_output=True, timeout=5).returncode, 0)

    def test_save_key_locally_preserves_other_configuration(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'.env'
            path.write_text('# local\nUPSTREAM_API_KEY=old\nAGENT_TIMEZONE=Asia/Tomsk\n')
            save_env({'UPSTREAM_API_KEY':'test-key','UPSTREAM_MODEL':'openai/example'}, path)
            self.assertIn('UPSTREAM_API_KEY=test-key', path.read_text())
            self.assertIn('AGENT_TIMEZONE=Asia/Tomsk', path.read_text())
            self.assertNotIn('old', path.read_text())
            if os.name != 'nt':
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_readiness_does_not_claim_verified_without_live_probes(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {}, clear=True):
            config = Config(root=Path(tmp)/'work', state=Path(tmp)/'state', demo=True)
            report = check(config)
            self.assertFalse(report['required_connections_verified'])
            self.assertTrue(all(c['status'] != 'verified' for c in report['checks']))
            self.assertEqual(next(c for c in report['checks'] if c['name']=='web_search')['status'], 'missing')


if __name__ == '__main__':
    unittest.main()
