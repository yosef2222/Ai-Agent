"""Real API benchmark; incurs model usage charged through the shared gateway budget. Run from repository root."""
import importlib.util,json,tempfile,time
from dataclasses import replace
from pathlib import Path
from assistant.config import Config
from assistant.core import Agent
from assistant.gateway import Gateway
from assistant.store import Store
from assistant.telemetry import Telemetry

run_id=str(time.time_ns());live=Config.load();account=Store(live.state/'agent.sqlite3')
spec=importlib.util.spec_from_file_location('assistant._baseline_core',Path(__file__).with_name('baselines')/'core_before_token_economy.py')
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
class Meter(Gateway):
 def __init__(self,label):
  super().__init__(live,account,Telemetry(live.state,live.otlp));self.label=label
 def complete(self,messages,tools=None,purpose='chat',max_tokens=None):
  return super().complete(messages,tools,purpose=self.label+':'+purpose,max_tokens=max_tokens)
seed=json.dumps({'ok':True,'result':{'content':'\n'.join('Строка '+str(i)+': учебные данные для проверки истории' for i in range(230))+'\nTARGET=violet-42'}},ensure_ascii=False)
scenarios=[('short','Ответь ровно: Соединение работает.',False),('old_unrelated','Сколько будет 7 умножить на 8? Ответь только числом, инструменты не нужны.',True),('old_detail','Какое значение TARGET было в ранее прочитанном файле? Файл удалён, не читай его заново. Возьми данные из истории; если доступен полный исторический результат, используй его. Ответь только значением.',True),('file_workflow','Создай файл check.txt с содержимым TOKEN_TEST_OK и прочитай его для проверки. Ответь кратко.',False)]
report={'cases':[],'scope':'Same synthetic prompts, clean isolated workspace/state per case; real model, one run per variant. Provider usage, not byte estimates. No personal data.'}
for label,cls in [('before',module.Agent),('after',Agent)]:
 for name,prompt,history in scenarios:
  with tempfile.TemporaryDirectory() as tmp:
   root=Path(tmp);config=replace(live,root=root/'work',state=root/'state',otlp='')
   agent=cls(config)
   if label=='before':
    agent.tools.registry.pop('history_tool_result',None)
    agent.tools.definitions=lambda: [v[0] for v in agent.tools.registry.values()]
   meter=Meter('economy_'+run_id+'_'+label+'_'+name);agent.gateway=meter
   if history:
    agent.store.save_history('default',[{'role':'user','content':'Прочитай старый файл data.txt.'},{'role':'assistant','tool_calls':[{'id':'call_history_fixture','type':'function','function':{'name':'read_file','arguments':'{"path":"data.txt"}'}}]},{'role':'tool','tool_call_id':'call_history_fixture','content':seed},{'role':'assistant','content':'Файл прочитан.'}])
   started=time.monotonic()
   try:answer=agent.run(prompt);status='done'
   except Exception as exc:answer=str(exc);status='failed'
   with account.connect() as db:
    usages=db.execute('SELECT input_tokens,output_tokens,cost FROM usage WHERE purpose LIKE ?', (meter.label+':%',)).fetchall()
   quality=status=='done' and (('56' in answer) if name=='old_unrelated' else ('violet-42' in answer) if name=='old_detail' else (root/'work/check.txt').read_text().rstrip('\n')=='TOKEN_TEST_OK' if name=='file_workflow' and (root/'work/check.txt').exists() else name=='short')
   row={'variant':label,'case':name,'status':status,'quality_pass':quality,'calls':len(usages),'input_tokens':sum(u[0] for u in usages),'output_tokens':sum(u[1] for u in usages),'cost_usd':sum(u[2] for u in usages),'seconds':round(time.monotonic()-started,2),'answer':answer,'tool_calls':[call for m in agent.store.history('default') for call in m.get('tool_calls',[])]}
   report['cases'].append(row);print(json.dumps(row,ensure_ascii=False),flush=True);agent.close()
   Path('docs/token-economy-benchmark.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n')
for variant in ['before','after']:
 rows=[r for r in report['cases'] if r['variant']==variant]
 report[variant]={key:sum(r[key] for r in rows) for key in ['calls','input_tokens','output_tokens','cost_usd']}
 report[variant]['quality_pass']=all(r['quality_pass'] for r in rows)
report['input_reduction_percent']=round(100*(1-report['after']['input_tokens']/report['before']['input_tokens']),2)
report['total_reduction_percent']=round(100*(1-(report['after']['input_tokens']+report['after']['output_tokens'])/(report['before']['input_tokens']+report['before']['output_tokens'])),2)
Path('docs/token-economy-benchmark.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n')
print(json.dumps({k:v for k,v in report.items() if k!='cases'},ensure_ascii=False),flush=True)
