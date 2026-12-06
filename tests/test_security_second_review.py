"""Independent second-review abuse cases; only dummy state and local fixtures."""
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch
from assistant.config import Config
from assistant.core import Agent
from assistant.integrations import calendar_ics,parse_ics
from assistant.mcp import MCPClient


class SecondReviewTests(unittest.TestCase):
    def test_calendar_cr_cannot_create_properties_or_events(self):
        for title in ['safe\rLOCATION:INJECTED','safe\r\nLOCATION:INJECTED','safe\nLOCATION:INJECTED']:
            event={'id':'dummy','title':title,'description':'text\rEND:VEVENT\rBEGIN:VEVENT\rSUMMARY:EXTRA',
                   'start':'2027-01-03T10:00+07:00','end':'2027-01-03T11:00+07:00'}
            encoded=calendar_ics([event]);parsed=parse_ics(encoded)
            self.assertEqual(len(parsed),1)
            self.assertNotIn('LOCATION',parsed[0])
            self.assertEqual(parsed[0]['SUMMARY'],title.replace('\r\n','\n').replace('\r','\n'))

    def test_explicit_tool_permission_compares_json_types(self):
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp);agent=Agent(Config(root=base/'work',state=base/'state',demo=True))
            self.addCleanup(agent.close)
            calls=[]
            agent.tools.add('typed_probe',{'type':'object','properties':{'flag':{'type':'boolean'}},'required':['flag'],'additionalProperties':False},lambda flag:calls.append(flag))
            reply={'role':'assistant','tool_calls':[{'id':'dummy','type':'function','function':{'name':'typed_probe','arguments':'{"flag":true}'}}]}
            with patch.object(agent.gateway,'complete',side_effect=[reply,{'role':'assistant','content':'done'}]):
                agent.run('/tool typed_probe {"flag":1}')
            self.assertEqual(calls,[])
            self.assertEqual(len(agent.tools.approvals.pending('default')),1)

    def test_mcp_stdin_backpressure_obeys_request_timeout(self):
        script='''import json,sys,time
for line in sys.stdin:
 r=json.loads(line)
 if r.get('method')=='initialize':
  print(json.dumps({'jsonrpc':'2.0','id':r['id'],'result':{'protocolVersion':'2025-06-18'}}),flush=True)
 elif r.get('method')=='notifications/initialized':
  time.sleep(0.7)
 elif 'id' in r:
  print(json.dumps({'jsonrpc':'2.0','id':r['id'],'result':{'ok':True}}),flush=True)
'''
        client=MCPClient([sys.executable,'-c',script],timeout=1)
        client.timeout=.1
        try:
            start=time.monotonic()
            with self.assertRaises(TimeoutError):client.call('demo',{'text':'x'*150000})
            self.assertLess(time.monotonic()-start,.5)
        finally:client.close()

    def test_loopback_api_is_not_anonymous_when_env_token_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp)
            with socket.socket() as sock:
                sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
            script='from pathlib import Path; from assistant.config import Config; from assistant.core import Agent; from assistant.server import serve; import sys; b=Path(sys.argv[1]); serve(Agent(Config(root=b/"work",state=b/"state",demo=True)),port=int(sys.argv[2]))'
            env={**os.environ,'TELEGRAM_BOT_TOKEN':''}
            process=subprocess.Popen([sys.executable,'-c',script,str(base),str(port)],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
            try:
                base_url=f'http://127.0.0.1:{port}'
                for _ in range(100):
                    try:
                        urllib.request.urlopen(base_url+'/',timeout=1).close();break
                    except OSError:
                        if process.poll() is not None:raise RuntimeError(process.stderr.read().decode())
                        time.sleep(.02)
                with self.assertRaises(urllib.error.HTTPError) as error:urllib.request.urlopen(base_url+'/api/state',timeout=2)
                self.assertEqual(error.exception.code,401)
                # This is a generated test-only token; no real user credential is read.
                token_path=base/'state/api-token'
                token=token_path.read_text().strip()
                self.assertGreaterEqual(len(token),32)
                self.assertEqual(token_path.stat().st_mode & 0o777,0o600)
                bad=urllib.request.Request(base_url+'/api/state',headers={'Authorization':'Bearer \xff'})
                with self.assertRaises(urllib.error.HTTPError) as malformed:urllib.request.urlopen(bad,timeout=2)
                self.assertEqual(malformed.exception.code,401)
                request=urllib.request.Request(base_url+'/api/state',headers={'Authorization':'Bearer '+token})
                with urllib.request.urlopen(request,timeout=2) as response:self.assertEqual(response.status,200)
            finally:
                process.terminate();process.wait(timeout=5);process.stderr.close()

    def test_api_key_file_rejects_symlinks_hardlinks_and_public_permissions(self):
        from assistant.api_auth import ensure_api_token,read_api_token
        with tempfile.TemporaryDirectory() as tmp:
            state=Path(tmp);config=Config(root=state/'work',state=state)
            ensure_api_token(config)
            original=config.api_token
            self.assertEqual(read_api_token(state),original)
            path=state/'api-token';path.chmod(0o644)
            with self.assertRaises(PermissionError):read_api_token(state)
            path.chmod(0o600);path.rename(state/'original')
            path.symlink_to(state/'original')
            with self.assertRaises(OSError):read_api_token(state)
            path.unlink();path.hardlink_to(state/'original')
            with self.assertRaises(PermissionError):read_api_token(state)

    def test_cli_loads_generated_key_and_env_overrides_it(self):
        from assistant.api_auth import ensure_api_token
        with tempfile.TemporaryDirectory() as tmp:
            state=Path(tmp)/'state';config=Config(root=Path(tmp)/'work',state=state)
            ensure_api_token(config)
            with patch.dict(os.environ,{'AGENT_STATE':str(state),'AGENT_API_TOKEN':''}),patch('assistant.config.Path.exists',return_value=False):
                loaded=Config.load(demo=True)
            self.assertEqual(loaded.api_token,config.api_token)
            with patch.dict(os.environ,{'AGENT_STATE':str(state),'AGENT_API_TOKEN':'explicit-test-value'}),patch('assistant.config.Path.exists',return_value=False):
                self.assertEqual(Config.load(demo=True).api_token,'explicit-test-value')

    def test_dns_deadline_includes_resolution(self):
        from assistant.http_security import public_addresses
        from assistant.security import task_deadline
        def stalled(*args,**kwargs):
            time.sleep(.2)
            return [(socket.AF_INET,socket.SOCK_STREAM,6,'',('8.8.8.8',443))]
        start=time.monotonic()
        with patch('assistant.http_security.socket.getaddrinfo',side_effect=stalled),task_deadline(.02):
            with self.assertRaises(TimeoutError):public_addresses('https://market.example')
        self.assertLess(time.monotonic()-start,.15)

    def test_root_submission_templates_do_not_follow_links(self):
        from examples.package_submission import submission_files
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp);secret=base/'private';secret.write_text('DUMMY_SECRET')
            (base/'.env.example').symlink_to(secret)
            (base/'README.md').hardlink_to(secret)
            (base/'pyproject.toml').write_text('[project]')
            selected=submission_files(base)
            self.assertNotIn(base/'.env.example',selected)
            self.assertNotIn(base/'README.md',selected)
            self.assertIn(base/'pyproject.toml',selected)

    def test_budget_lock_wait_obeys_task_deadline(self):
        from assistant.runtime import file_mutex
        from assistant.security import task_deadline
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'budget.lock';outcome=[]
            def wait_for_lock():
                try:
                    with task_deadline(.03),file_mutex(path):outcome.append('acquired')
                except TimeoutError:outcome.append('timeout')
            with file_mutex(path):
                worker=threading.Thread(target=wait_for_lock);worker.start()
                try:
                    worker.join(.2)
                    self.assertFalse(worker.is_alive(),'Budget lock ignored task deadline')
                    self.assertEqual(outcome,['timeout'])
                finally:pass
            worker.join(1)

    def test_common_credential_files_and_backups_are_not_read_or_exported(self):
        from assistant.files import Files
        from assistant.sandbox import Sandbox
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp);files=Files(base/'work')
            names=['.netrc','.npmrc','.pypirc','.git-credentials','backup.env','secrets.yaml','.docker/config.json','.kube/config','backup.db']
            for name in names:
                path=files.root/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_text('DUMMY_CREDENTIAL')
                with self.assertRaises(PermissionError):files.read(name)
            sandbox=Sandbox(Config(root=files.root,state=base/'state'))
            try:
                with sandbox.snapshot() as directory:self.assertEqual(list(Path(directory).rglob('*')),[])
            finally:sandbox.close()

    def test_budget_storage_failure_prevents_provider_call(self):
        import sqlite3
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp);agent=Agent(Config(root=base/'work',state=base/'state',demo=False))
            self.addCleanup(agent.close)
            response=Mock();response.read.return_value=b'{"usage":{"prompt_tokens":1,"completion_tokens":1},"choices":[{"message":{"role":"assistant","content":"ok"}}]}'
            transport=Mock();transport.__enter__=Mock(return_value=response);transport.__exit__=Mock(return_value=False)
            with patch.object(agent.gateway,'_charge',side_effect=sqlite3.OperationalError('dummy database full')),patch('assistant.gateway.safe_open',return_value=transport) as network:
                with self.assertRaises((sqlite3.OperationalError,RuntimeError)):agent.gateway.complete([{'role':'user','content':'dummy'}])
                network.assert_not_called()

    def test_budget_reservation_survives_abrupt_interruption(self):
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp);agent=Agent(Config(root=base/'work',state=base/'state',demo=False))
            self.addCleanup(agent.close)
            with patch('assistant.gateway.safe_open',side_effect=SystemExit('simulated crash')):
                with self.assertRaises(SystemExit):agent.gateway.complete([{'role':'user','content':'dummy'}])
            self.assertGreater(agent.store.spend(),0)
            self.assertTrue(agent.store.rows('usage')[0]['purpose'].endswith(':reserved'))

    def test_budget_finalization_failure_keeps_conservative_reservation(self):
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp);agent=Agent(Config(root=base/'work',state=base/'state',demo=False))
            self.addCleanup(agent.close)
            response=Mock();response.read.return_value=b'{"usage":{"prompt_tokens":1,"completion_tokens":1},"choices":[{"message":{"role":"assistant","content":"ok"}}]}'
            transport=Mock();transport.__enter__=Mock(return_value=response);transport.__exit__=Mock(return_value=False)
            with patch('assistant.gateway.safe_open',return_value=transport),patch.object(agent.gateway,'_settle',side_effect=OSError('simulated failure')):
                with self.assertRaises(RuntimeError):agent.gateway.complete([{'role':'user','content':'dummy'}])
            self.assertGreater(agent.store.spend(),.000005)
            self.assertEqual(len(agent.store.rows('usage')),1)


if __name__=='__main__':unittest.main()
