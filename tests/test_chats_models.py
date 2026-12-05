import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from assistant.config import Config
from assistant.core import Agent
from assistant.store import Store


class ChatModelTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        base=Path(self.tmp.name)
        self.agent=Agent(Config(root=base/'work',state=base/'state',demo=True))
        self.addCleanup(self.agent.close)
        self.store=self.agent.store

    def profile(self,**updates):
        return {'label':'Другая модель','kind':'gateway','model':'other_alias',
                'input_price':.5,'output_price':2,**updates}

    def test_histories_memories_and_archives_are_separate(self):
        a=self.store.create_chat('Учёба')['id'];b=self.store.create_chat('Личное')['id']
        self.agent.run('Запомни: секретный маркер DELPHIN_A',a)
        answer=self.agent.run('Вспомни DELPHIN_A',b)
        self.assertNotIn('DELPHIN_A',json.dumps(self.store.recall('DELPHIN_A',session=b)))
        self.assertNotIn('секретный маркер',answer)
        self.assertTrue(self.store.recall('DELPHIN_A',session=a))
        self.assertFalse(any('секретный маркер' in str(m) for m in self.store.history(b)))
        self.store.archive_history(a,[{'role':'tool','tool_call_id':'private','content':'{"ok":true}'}])
        with self.assertRaises(ValueError):self.store.historical_tool_result(b,'private')

    def test_existing_database_migrates_without_losing_history_or_memory(self):
        path=Path(self.tmp.name)/'old.db'
        with sqlite3.connect(path) as db:
            db.execute('CREATE TABLE sessions(id TEXT PRIMARY KEY,history TEXT NOT NULL)')
            db.execute('INSERT INTO sessions VALUES (?,?)',('default','[{"role":"user","content":"старое"}]'))
            db.execute('CREATE TABLE memories(id TEXT PRIMARY KEY,text TEXT,embedding TEXT)')
            db.execute('INSERT INTO memories VALUES (?,?,?)',('m','старое','[1]'))
        migrated=Store(path)
        self.assertEqual(migrated.history('default')[0]['content'],'старое')
        self.assertEqual(migrated.chat('default')['title'],'Общий чат')
        with migrated.connect() as db:self.assertEqual(db.execute('SELECT session FROM memories').fetchone()[0],'default')

    def test_queued_task_keeps_model_and_agent_restores_default(self):
        with patch.object(self.agent.models,'available',return_value=['other_alias']):
            profile=self.agent.models.add(self.profile())
        chat=self.store.create_chat('Модель A',profile['id'])
        ident=self.store.enqueue(chat['id'],'Покажи файлы')
        self.store.update_chat(chat['id'],model_id='default')
        self.assertEqual(self.store.task_model(ident),profile['id'])
        self.agent.run('Покажи файлы',chat['id'],model_id=self.store.task_model(ident))
        self.assertEqual(self.store.rows('usage')[0]['model'],'other_alias')
        self.assertEqual(self.agent.gateway.config.model,'assistant')

    def test_upstream_key_only_goes_to_gateway(self):
        secret='test-provider-secret'
        with patch.object(self.agent.models,'management',return_value={'model_info':{'id':'proxy-id'}}) as management:
            profile=self.agent.models.add(self.profile(kind='upstream',model='openai/my-model',api_base='https://api.example.test/v1',api_key=secret))
        self.assertEqual(management.call_args.args[0],'/model/new')
        self.assertEqual(management.call_args.args[1]['litellm_params']['api_key'],secret)
        self.assertNotIn(secret,json.dumps(self.agent.models.list()))
        with self.store.connect() as db:
            self.assertNotIn(secret,db.execute('SELECT data FROM model_profiles WHERE id=?',(profile['id'],)).fetchone()[0])

    def test_invalid_profiles_are_rejected_before_registration(self):
        for update in [{'input_price':-1},{'output_price':float('nan')},
                       {'api_base':'https://user:secret@example.org','kind':'upstream','model':'openai/x','api_key':'secret'},
                       {'context_tokens':100}]:
            with patch.object(self.agent.models,'management') as management:
                with self.assertRaises(ValueError):self.agent.models.add(self.profile(**update))
                management.assert_not_called()

    def test_profile_in_use_cannot_be_deleted(self):
        with patch.object(self.agent.models,'available',return_value=['other_alias']):
            profile=self.agent.models.add(self.profile())
        self.store.create_chat('Чат',profile['id'])
        with self.assertRaises(ValueError):self.agent.models.delete(profile['id'])
        reopened=Store(self.store.path)
        self.assertEqual(reopened.chats()[0]['title'],'Чат')
