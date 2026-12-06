import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from assistant.cli_commands import Commands
from assistant.core import Agent
from assistant.config import Config


class UI:
    terminal=False
    def __init__(self):self.outputs=[]
    def result(self,text,failed=False):self.outputs.append(text)
    def task(self,ident):pass
    def waiting(self):pass


class CLICommandsTests(unittest.TestCase):
    def setUp(self):
        self.ui=UI();self.calls=[]
        self.state={'chat':{'id':'default','title':'Общий','model_id':'default'},
            'chats':[{'id':'default','title':'Общий','model_id':'default'},{'id':'other','title':'Учёба','model_id':'default'}],
            'models':[{'id':'default','label':'Модель','input_price':1,'output_price':2}],
            'history':[],'tasks':[],'spend':0,'budget':2,'input_tokens':0,'totals':{},'model_label':'Модель','demo':True,'timezone':'Asia/Tomsk'}
        def request(path,data=None):
            self.calls.append((path,copy.deepcopy(data)))
            if path=='/api/capabilities':return {'skills':[{'name':'plan','description':'План','path':'.skills/plan/SKILL.md'}],
                'mcp':[{'name':'demo','running':True,'tools':['mcp_demo_echo']}],
                'tools':[{'function':{'name':'list_tree','description':'Дерево','parameters':{}}}]}
            if path=='/api/chats':return {'id':'new-id','title':data['title']}
            if path in {'/api/commands','/api/tasks'}:return {'id':'task'}
            if path=='/api/tasks/task':return {'status':'done','result':'{"ok":true}'}
            if path.startswith('/api/state'):return self.state
            if path=='/api/models':return {'id':'model-id','label':data['label']}
            return {}
        self.cli=Commands(request,self.ui)

    def test_metadata_commands_do_not_enqueue_or_use_model(self):
        for line in ('/help','/skills','/mcp','/tools','/tools list_tree','/usage','/status','/notifications'):
            self.assertTrue(self.cli.handle(line))
        self.assertFalse(any(path in {'/api/tasks','/api/commands'} for path,_ in self.calls))
        self.assertIn('plan','\n'.join(self.ui.outputs))

    def test_skill_read_and_mcp_call_are_explicit_tools(self):
        self.cli.handle('/skills plan')
        self.cli.handle('/mcp call demo echo {"text":"hello"}')
        payloads=[data for path,data in self.calls if path=='/api/commands']
        self.assertEqual(payloads[0]['name'],'read_file')
        self.assertEqual(payloads[0]['arguments']['path'],'.skills/plan/SKILL.md')
        self.assertEqual(payloads[1]['name'],'mcp_demo_echo')
        self.assertEqual(payloads[1]['arguments'],{'text':'hello'})

    def test_shell_text_is_forwarded_unchanged_and_json_is_validated(self):
        command='printf "$HOME"; echo `whoami`'
        self.cli.handle('/shell '+command)
        payload=[data for path,data in self.calls if path=='/api/commands'][0]
        self.assertEqual(payload['arguments'],{'command':command,'shell':'sh'})
        self.assertEqual(payload['kind'],'tool')
        with self.assertRaises(ValueError):self.cli.handle('/write not-json')
        with self.assertRaises(ValueError):self.cli.handle('/tool read_file []')

    def test_changing_chat_applies_to_following_jobs(self):
        self.cli.handle('/new Проект')
        self.cli.handle('/memory save факт')
        payload=next(data for path,data in self.calls if path=='/api/commands')
        self.assertEqual(payload['session'],'new-id')
        self.cli.handle('/chat Учёба')
        self.cli.handle('Привет')
        self.assertEqual(self.calls[-2],('/api/tasks',{'prompt':'Привет','session':'other','channel':'cli'}))

    def test_unknown_command_never_becomes_llm_prompt(self):
        with self.assertRaises(ValueError):self.cli.handle('/something')
        self.assertEqual(self.calls,[])
        self.assertFalse(self.cli.handle('/quit'))

    def test_compaction_and_live_doctor_are_queued_explicitly(self):
        self.cli.handle('/compact');self.cli.handle('/doctor live')
        payloads=[data for path,data in self.calls if path=='/api/commands']
        self.assertEqual([p['kind'] for p in payloads],['compact','doctor'])
        self.assertTrue(payloads[1]['live'])

    def test_model_wizard_does_not_echo_key_or_put_it_in_chat(self):
        inputs=['Моя модель','1','openai/test','https://api.example.test/v1','0.3','1.2','','']
        with patch('builtins.input',side_effect=inputs),patch('getpass.getpass',return_value='private-test-key'):
            self.cli.handle('/models add')
        self.assertNotIn('private-test-key','\n'.join(self.ui.outputs))
        payload=next(data for path,data in self.calls if path=='/api/models')
        self.assertEqual(payload['api_key'],'private-test-key')
        self.assertFalse(any(path in {'/api/tasks','/api/commands'} for path,_ in self.calls))

    def test_explicit_tool_protocol_and_forced_compaction_preserve_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp);agent=Agent(Config(root=base/'work',state=base/'state',demo=True))
            self.addCleanup(agent.close)
            chat=agent.store.create_chat('CLI')['id']
            first=agent.run_tool('memory_save',{'text':'CLI_CODE'},chat)
            agent.run_tool('memory_search',{'query':'CLI_CODE'},chat)
            self.assertTrue(first['ok'])
            self.assertEqual(agent.store.usage_totals()['calls'],0)
            history=agent.store.history(chat)
            call_id=history[2]['tool_call_id']
            self.assertEqual(history[1]['tool_calls'][0]['id'],call_id)
            compacted=agent.compact_chat(chat)
            self.assertTrue(compacted['compacted'])
            self.assertEqual(agent.store.historical_tool_result(chat,call_id),first)
            self.assertEqual(agent.store.history('default'),[])
