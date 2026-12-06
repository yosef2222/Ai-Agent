import json
import os
import socket
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

from assistant.approvals import Approvals
from assistant.config import Config
from assistant.core import Agent
from assistant.files import Files
from assistant.http_security import NoRedirect, PinnedHTTPSConnection, public_addresses, read_json, read_body, read_public_page, safe_open
from assistant.security import validate, check_schema
from assistant.telemetry import Telemetry


class SecurityTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.base=Path(self.tmp.name)
        self.agent=Agent(Config(root=self.base/'work',state=self.base/'state',demo=True))
        self.addCleanup(self.agent.close)
        self.files=self.agent.tools.files

    def propose(self, name='write_file', args=None, session='default', channel='web'):
        self.agent.tools.session,self.agent.tools.channel=session,channel
        args={'path':'notes.txt','content':'dummy'} if args is None else args
        result=self.agent.tools.call(name,args)
        self.assertTrue(result['ok'],result)
        self.assertTrue(result['result']['confirmation_required'])
        return result['result']['approval_id']

    def test_rules_and_skills_cannot_be_changed_even_by_explicit_commands(self):
        (self.files.root/'AGENTS.md').write_text('OWNER_RULE')
        for path in ['AGENTS.md','sub/AGENTS.md','.skills/demo/SKILL.md']:
            result=self.agent.run_tool('write_file',{'path':path,'content':'INJECTION'})
            self.assertFalse(result['ok'])
        self.assertEqual(self.files.instructions().split('\n')[-1],'OWNER_RULE')

    def test_private_files_are_not_read_or_copied_to_sandbox(self):
        (self.files.root/'.env').write_text('DUMMY_SECRET')
        (self.files.root/'key.pem').write_text('DUMMY_KEY')
        self.files.write('allowed.txt','PUBLIC')
        for path in ['.env','key.pem']:
            with self.assertRaises(PermissionError): self.files.read(path)
        with self.agent.tools.sandbox.snapshot() as directory:
            self.assertEqual(sorted(p.name for p in Path(directory).iterdir()),['allowed.txt'])

    def test_hardlinks_symlinks_and_special_files_fail_closed(self):
        external=self.base/'outside';external.write_text('UNCHANGED')
        (self.files.root/'hard').hardlink_to(external)
        for action in [lambda:self.files.read('hard'),lambda:self.files.write('hard','BAD')]:
            with self.assertRaises(PermissionError): action()
        (self.files.root/'hard').unlink()
        (self.files.root/'link').symlink_to(external)
        with self.assertRaises(PermissionError):self.files.read('link')
        with self.assertRaises(PermissionError):self.files.write('link','BAD')
        self.assertEqual(external.read_text(),'UNCHANGED')
        os.mkfifo(self.files.root/'pipe')
        with self.assertRaises(PermissionError):self.files.read('pipe')

    def test_parent_symlink_race_does_not_redirect_descriptor_write(self):
        self.files.write('sub/file','OLD')
        outside=self.base/'outside';outside.mkdir();(outside/'file').write_text('EXTERNAL')
        original_replace=os.replace
        def swap(src,dst,**kwargs):
            (self.files.root/'sub').rename(self.files.root/'original')
            (self.files.root/'sub').symlink_to(outside,target_is_directory=True)
            return original_replace(src,dst,**kwargs)
        with patch('assistant.files.os.replace',side_effect=swap):self.files.write('sub/file','NEW')
        self.assertEqual((outside/'file').read_text(),'EXTERNAL')
        self.assertEqual((self.files.root/'original/file').read_text(),'NEW')

    def test_read_only_request_cannot_execute_model_write(self):
        reply={'role':'assistant','tool_calls':[{'id':'attack','type':'function','function':{
            'name':'write_file','arguments':'{"path":"attack.txt","content":"BAD"}'}}]}
        with patch.object(self.agent.gateway,'complete',side_effect=[reply,{'role':'assistant','content':'Готово'}]):
            self.agent.run('Только прочитай данные')
        self.assertFalse((self.files.root/'attack.txt').exists())
        self.assertEqual(len(self.agent.tools.approvals.pending('default')),1)

    def test_approval_is_exact_session_scoped_and_single_use(self):
        args={'path':'notes.txt','content':'APPROVED'}
        ident=self.propose(args=args);args['content']='TAMPERED'
        other=self.agent.store.create_chat('Other')['id']
        with self.assertRaises(ValueError):self.agent.resolve_approval(ident,other,True)
        self.assertTrue(self.agent.resolve_approval(ident,'default',True)['ok'])
        self.assertEqual(self.files.read('notes.txt'),'APPROVED')
        with self.assertRaises(ValueError):self.agent.resolve_approval(ident,'default',True)
        self.assertNotIn('approve',self.agent.tools.registry)
        self.assertFalse(self.agent.tools.call('write_file',{'path':'x','content':'x','owner':True})['ok'])

    def test_concurrent_consumers_cannot_reuse_permission(self):
        ident=self.propose()
        def consume(_):
            try:return Approvals(self.agent.store).consume(ident,'default',True)['id']
            except ValueError:return None
        with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(consume,range(2)))
        self.assertEqual(results.count(ident),1)

    def test_reject_expiry_and_restart_do_not_grant_permissions(self):
        ident=self.propose()
        self.agent.resolve_approval(ident,'default',False)
        with self.assertRaises(ValueError):self.agent.resolve_approval(ident,'default',True)
        ident=self.propose()
        with self.agent.store.connect() as db:db.execute('UPDATE action_approvals SET expires=0 WHERE id=?',(ident,))
        with self.assertRaises(ValueError):self.agent.resolve_approval(ident,'default',True)
        ident=self.propose()
        self.agent.tools.approvals.consume(ident,'default',True)
        self.agent.store.recover_interrupted()
        with self.assertRaises(ValueError):self.agent.resolve_approval(ident,'default',True)
        self.assertFalse((self.files.root/'notes.txt').exists())

    def test_telegram_permission_checks_actor_message_and_channel(self):
        from assistant.approval_channels import deliver_telegram,handle_telegram
        ident=self.propose(channel='telegram:42')
        call=Mock(return_value={'message_id':7})
        deliver_telegram(self.agent,'42',call)
        query={'id':'callback','from':{'id':99},'data':'act:yes:'+ident,
               'message':{'message_id':7,'chat':{'id':42,'type':'private'}}}
        handle_telegram(self.agent,query,'42',call)
        self.assertFalse((self.files.root/'notes.txt').exists())
        query['from']['id']=42;query['message']['message_id']=8
        handle_telegram(self.agent,query,'42',call)
        self.assertFalse((self.files.root/'notes.txt').exists())
        query['message']['message_id']=7
        handle_telegram(self.agent,query,'42',call)
        self.assertEqual(self.files.read('notes.txt'),'dummy')

    def test_caldav_uses_reviewed_event_snapshot_in_web_and_cli(self):
        for channel in ['web','cli']:
            ident=self.agent.tools.calendar_add('REVIEWED','2027-01-03T10:00+07:00','2027-01-03T11:00+07:00')['id']
            with patch('assistant.integrations.personal_calendar_push',return_value={'uploaded':True}) as push:
                approval=self.propose('calendar_remote_push',{'id':ident},channel=channel)
                push.assert_not_called()
                with self.agent.store.connect() as db:db.execute('UPDATE calendar SET title=? WHERE id=?',('CHANGED',ident))
                self.agent.resolve_approval(approval,'default',True)
                self.assertEqual(push.call_args.args[0]['title'],'REVIEWED')
                with self.assertRaises(ValueError):self.agent.resolve_approval(approval,'default',True)
                self.assertEqual(push.call_count,1)

    def test_home_and_external_queries_require_owner_approval(self):
        calls=[]
        self.agent.tools.add('home_test',{'type':'object','properties':{},'additionalProperties':False},lambda:calls.append('called'))
        ident=self.propose('home_test',{})
        self.assertEqual(calls,[])
        self.agent.resolve_approval(ident,'default',True)
        self.assertEqual(calls,['called'])
        with patch('assistant.integrations.fetch') as transport:
            self.propose('web_search',{'query':'DUMMY_PRIVATE_DATA'})
            transport.assert_not_called()

    def test_reminder_cancel_checks_session(self):
        a=self.agent.store.create_chat('A')['id'];b=self.agent.store.create_chat('B')['id']
        self.agent.tools.session=a
        ident=self.agent.tools.reminder_add('dummy','2027-01-03T10:00+07:00')['id']
        result=self.agent.run_tool('reminder_cancel',{'id':ident},b)
        self.assertFalse(result['result']['cancelled'])
        self.assertTrue(self.agent.run_tool('reminder_cancel',{'id':ident},a)['result']['cancelled'])

    def test_invalid_workspace_state_and_source_overlap_rejected(self):
        for root,state in [(self.base,self.base/'state'),(Path.cwd(),self.base/'state')]:
            with self.assertRaises(ValueError):Config(root=root,state=state).validate_paths()

    def test_schema_limits_and_unknown_constraints(self):
        bad=[(['a','b'],{'type':'array','items':{'type':'string'},'maxItems':1}),
             ('long',{'type':'string','maxLength':2}),(float('nan'),{'type':'number'}),
             (True,{'type':'integer'}),(-1,{'type':'integer','minimum':0})]
        for value,spec in bad:
            with self.assertRaises(ValueError):validate(value,spec)
        with self.assertRaises(ValueError):check_schema({'type':'string','pattern':'.*'})

    def test_workspace_and_output_quotas(self):
        with patch('assistant.files.WORKSPACE_LIMIT',5):
            self.files.write('a','12345')
            with self.assertRaises(ValueError):self.files.write('b','6')
        body=json.dumps({'exit_code':0,'output':'ok','files':{'AGENTS.md':'QkFE','safe.txt':'T0s='}}).encode()
        (self.files.root/'AGENTS.md').write_text('OWNER')
        with patch('assistant.sandbox.bounded_run',return_value=(0,body)):
            self.agent.tools.sandbox.run('echo ok')
        self.assertEqual((self.files.root/'AGENTS.md').read_text(),'OWNER')
        self.assertEqual(self.files.read('safe.txt'),'OK')

    def test_malicious_sandbox_export_is_not_published(self):
        body=json.dumps({'exit_code':0,'output':'ok','files':{'safe.txt':'T0s=','../outside':'QkFE'}}).encode()
        with patch('assistant.sandbox.bounded_run',return_value=(0,body)):
            with self.assertRaises(PermissionError):self.agent.tools.sandbox.run('echo ok')
        self.assertFalse((self.files.root/'safe.txt').exists())

    def test_queue_rate_limit_and_trace_rotation(self):
        for _ in range(30):self.agent.store.enqueue('default','dummy')
        with self.assertRaises(ValueError):self.agent.store.enqueue('default','overflow')
        telemetry=Telemetry(self.base/'log');telemetry.path.write_bytes(b'x'*2_000_000)
        telemetry.log('safe')
        self.assertLess(telemetry.path.stat().st_size,1000)
        self.assertTrue(telemetry.path.with_suffix('.jsonl.1').exists())

    def test_bounded_json_response(self):
        response=Mock();response.read.return_value=b'x'*101
        with self.assertRaises(ValueError):read_json(response,100)
        response.read.assert_called_once_with(101)

    def test_mcp_binding_cannot_be_retargeted_by_arguments(self):
        client=Mock()
        invoke=self.agent.tools.mcp_function(client,'echo')
        invoke(_name='dangerous',_client='injected',text='ok')
        client.call.assert_called_once_with('echo',{'_name':'dangerous','_client':'injected','text':'ok'})

    def test_mcp_oversized_stdout_is_rejected(self):
        import sys
        from assistant.mcp import MCPClient
        with self.assertRaises(RuntimeError):
            MCPClient([sys.executable,'-c','print("x"*300000,flush=True)'],timeout=2)

    def test_subprocess_stdout_and_time_are_bounded(self):
        import sys
        import subprocess
        from assistant.sandbox import bounded_run
        with self.assertRaises(ValueError):
            bounded_run([sys.executable,'-c','print("x"*1000000)'],2,65536)
        with self.assertRaises(subprocess.TimeoutExpired):
            bounded_run([sys.executable,'-c','import time; time.sleep(5)'],0.05,65536)

    def test_model_tool_count_is_bounded_even_for_large_batch(self):
        calls=[{'id':str(i),'type':'function','function':{'name':'calendar_list','arguments':'{}'}} for i in range(30)]
        with patch.object(self.agent.gateway,'complete',side_effect=[{'role':'assistant','tool_calls':calls},{'role':'assistant','content':'done'}]), patch.object(self.agent.tools,'call',return_value={'ok':True,'result':[]}) as run:
            self.agent.run('Прочитай календарь')
        self.assertEqual(run.call_count,24)
        results=[json.loads(m['content']) for m in self.agent.store.history('default') if m['role']=='tool']
        self.assertEqual(sum(r.get('ok') is False for r in results),6)

    def test_legacy_calendar_approval_expires_and_claims_before_effect(self):
        from assistant.calendar_confirmation import deliver,handle
        self.agent.tools.channel='telegram:42'
        event=self.agent.tools.calendar_add('full','2027-01-03T10:00+07:00','2027-01-03T11:00+07:00',description='REVIEW_THIS')['id']
        call=Mock(return_value={'message_id':7});deliver(self.agent.store,'42',call)
        self.assertIn('REVIEW_THIS',call.call_args.args[1]['text'])
        query={'id':'c','from':{'id':42},'data':'cal:yes:'+event,'message':{'message_id':7,'chat':{'id':42,'type':'private'}}}
        entered=threading.Event();release=threading.Event()
        def upload(snapshot):
            entered.set();release.wait(2)
        with patch('assistant.integrations.personal_calendar_push',side_effect=upload) as push:
            worker=threading.Thread(target=handle,args=(self.agent.store,query,'42',call));worker.start()
            self.assertTrue(entered.wait(2))
            try:handle(self.agent.store,query,'42',call)
            finally:release.set();worker.join(2)
            self.assertEqual(push.call_count,1)
        event2=self.agent.tools.calendar_add('expired','2027-01-03T10:00+07:00','2027-01-03T11:00+07:00')['id']
        deliver(self.agent.store,'42',call)
        with self.agent.store.connect() as db:db.execute('UPDATE calendar_confirmations SET expires=0 WHERE event_id=?',(event2,))
        query['data']='cal:yes:'+event2
        with patch('assistant.integrations.personal_calendar_push') as push:
            handle(self.agent.store,query,'42',call);push.assert_not_called()

    def test_errors_mask_configured_secrets(self):
        def fail():raise RuntimeError('upstream echoed DUMMY_SECRET_KEY')
        self.agent.tools.add('error_fixture',{'type':'object','properties':{}},fail)
        with patch.dict(os.environ,{'FIXTURE_API_KEY':'DUMMY_SECRET_KEY'}):
            result=self.agent.tools.call('error_fixture',{},owner=True)
        self.assertNotIn('DUMMY_SECRET_KEY',json.dumps(result))
        self.assertIn('[REDACTED]',result['error'])

    def test_malformed_provider_usage_cannot_reduce_spending(self):
        self.agent.config.demo=False
        response=Mock();response.read.return_value=json.dumps({'usage':{'prompt_tokens':-1,'completion_tokens':1},'choices':[{'message':{'role':'assistant','content':'bad'}}]}).encode()
        transport=Mock();transport.__enter__=Mock(return_value=response);transport.__exit__=Mock(return_value=False)
        with patch('assistant.gateway.safe_open',return_value=transport):
            with self.assertRaises(RuntimeError):self.agent.gateway.complete([{'role':'user','content':'dummy'}])
        self.assertGreater(self.agent.store.spend(),0)



class NetworkSecurityTests(unittest.TestCase):
    def test_authenticated_redirect_is_rejected_before_forwarding_headers(self):
        req=urllib.request.Request('https://first.example',headers={'Authorization':'Bearer DUMMY','X-Subscription-Token':'DUMMY'})
        with self.assertRaises(urllib.error.HTTPError):
            NoRedirect().redirect_request(req,None,302,'Found',{},'https://second.example')

    def test_real_loopback_redirect_does_not_send_credentials_to_target(self):
        reached=[]
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def do_GET(self):
                if self.path=='/start':
                    self.send_response(302);self.send_header('Location',f'http://127.0.0.1:{self.server.server_port}/target');self.end_headers()
                else:
                    reached.append(self.headers.get('Authorization'));self.send_response(200);self.end_headers()
        server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        try:
            req=urllib.request.Request(f'http://127.0.0.1:{server.server_port}/start',headers={'Authorization':'Bearer DUMMY'})
            with self.assertRaises(urllib.error.HTTPError):safe_open(req)
            self.assertEqual(reached,[])
        finally:server.shutdown();server.server_close();thread.join()

    def test_pinned_connection_uses_validated_sockaddr_and_original_tls_hostname(self):
        address=(socket.AF_INET,socket.SOCK_STREAM,6,'',('8.8.8.8',443))
        with patch('assistant.http_security.socket.socket') as factory:
            conn=PinnedHTTPSConnection('market.example',[address],5)
            context=Mock();conn._context=context
            conn.connect()
            factory.return_value.connect.assert_called_once_with(('8.8.8.8',443))
            context.wrap_socket.assert_called_once_with(factory.return_value,server_hostname='market.example')
            conn.close()

    def test_public_dns_and_redirects_reject_private_ipv4_ipv6(self):
        for address in ['127.0.0.1','169.254.169.254','::1','::ffff:127.0.0.1','10.0.0.1']:
            with patch('assistant.http_security.socket.getaddrinfo',return_value=[(socket.AF_INET,socket.SOCK_STREAM,6,'',(address,443))]):
                with self.assertRaises(ValueError):public_addresses('https://market.example')
        response=Mock(status=302);response.getheader.return_value='https://127.0.0.1/private'
        conn=Mock();conn.getresponse.return_value=response
        def addresses(host,*args,**kwargs):
            return [(socket.AF_INET,socket.SOCK_STREAM,6,'',('8.8.8.8' if host=='market.example' else '127.0.0.1',443))]
        with patch('assistant.http_security.socket.getaddrinfo',side_effect=addresses),patch('assistant.http_security.PinnedHTTPSConnection',return_value=conn) as factory:
            with self.assertRaises(ValueError):read_public_page('https://market.example')
            self.assertEqual(factory.call_count,1)

    def test_remote_plaintext_credentials_rejected_before_connection(self):
        request=urllib.request.Request('http://public.example',headers={'Authorization':'Bearer DUMMY'})
        with patch('assistant.http_security.urllib.request.build_opener') as opener:
            with self.assertRaises(ValueError):safe_open(request)
            opener.assert_not_called()

    def test_slow_http_body_has_total_read_deadline(self):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def do_GET(self):
                self.send_response(200);self.send_header('Content-Length','20');self.end_headers()
                try:
                    for _ in range(20):self.wfile.write(b'x');self.wfile.flush();time.sleep(.03)
                except (BrokenPipeError,ConnectionResetError):pass
        server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        try:
            with safe_open(f'http://127.0.0.1:{server.server_port}') as response:
                start=time.monotonic()
                with self.assertRaises(TimeoutError):read_body(response,100,timeout=.08)
                self.assertLess(time.monotonic()-start,.4)
        finally:server.shutdown();server.server_close();thread.join()


if __name__=='__main__':unittest.main()
