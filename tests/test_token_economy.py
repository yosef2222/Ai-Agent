import copy
import json
import tempfile
import unittest
from pathlib import Path
from assistant.context import dumps, model_messages, model_tool_result
from assistant.store import Store


class TokenEconomyTests(unittest.TestCase):
    def test_old_output_shortens_without_mutation_or_protocol_damage(self):
        messages = [{'role':'user','content':'Прочитай'},
            {'role':'assistant','tool_calls':[{'id':'one','function':{'name':'read_file','arguments':'{"path":"x"}'}}]},
            {'role':'tool','tool_call_id':'one','content':dumps({'ok':True,'result':{'content':'полный текст '*1000}})},
            {'role':'assistant','content':'Файл прочитан'}, {'role':'user','content':'Продолжим'},
            {'role':'assistant','tool_calls':[{'id':'two'}]},
            {'role':'tool','tool_call_id':'two','content':dumps({'ok':True,'result':'новые данные '*1000})}]
        original=copy.deepcopy(messages)
        reduced=model_messages(messages)
        self.assertEqual(messages,original)
        self.assertLess(len(dumps(reduced)),len(dumps(messages)))
        self.assertEqual(reduced[1],messages[1])
        self.assertEqual(reduced[2]['tool_call_id'],'one')
        self.assertTrue(json.loads(reduced[2]['content'])['historical_result_shortened'])
        self.assertEqual(reduced[-1],messages[-1])

    def test_error_output_is_not_shortened(self):
        error={'role':'tool','tool_call_id':'x','content':dumps({'ok':False,'error':'проблема '*1000})}
        self.assertEqual(model_messages([error,{'role':'user','content':'Исправь'}])[0],error)

    def test_offer_table_preserves_all_cells(self):
        offers=[{'title':'A','price':10,'currency':'EUR','in_stock':True},
                {'title':'B','price':20,'currency':'EUR','in_stock':None,'seller':'Shop'}]
        original={'ok':True,'result':{'offers':offers,'errors':[]}}
        reduced=model_tool_result('products_search',original)
        body=reduced['result']
        recovered=[dict(zip(body['offer_columns'],r)) for r in body['offers']]
        for expected,actual in zip(offers,recovered):
            for k,v in expected.items():self.assertEqual(actual[k],v)
        self.assertEqual(original['result']['offers'],offers)
        self.assertEqual(reduced['result']['errors'],[])

    def test_archived_result_retrieval_is_exact_and_session_scoped(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=Store(Path(tmp)/'db')
            result={'ok':True,'result':{'content':'начало '+('x'*5000)+' конец'}}
            messages=[{'role':'tool','tool_call_id':'original','content':dumps(result)}]
            s.archive_history('default',messages)
            s.save_history('default',[{'role':'assistant','content':'Сводка'}])
            self.assertEqual(s.historical_tool_result('default','original'),result)
            with self.assertRaises(ValueError):s.historical_tool_result('other','original')

    def test_large_archived_result_can_be_queried_without_full_resend(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=Store(Path(tmp)/'db')
            result={'ok':True,'result':'x'*20000+' TARGET=violet-42'}
            s.archive_history('default',[{'role':'tool','tool_call_id':'big','content':dumps(result)}])
            self.assertTrue(s.historical_tool_result('default','big')['truncated'])
            found=s.historical_tool_result('default','big',query='TARGET')
            self.assertTrue(found['found'])
            self.assertIn('violet-42',found['excerpt'])
            self.assertLess(len(dumps(found)),2000)
