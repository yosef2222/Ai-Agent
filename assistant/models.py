"""UI model profiles; credentials belong to the LiteLLM gateway, never chat history."""
from .http_security import safe_open, read_json
import json
import math
import os
import re
import urllib.parse
import urllib.request
import uuid
from dataclasses import replace
from .gateway import Gateway


class Models:
    def __init__(self, config, store, telemetry):
        self.config,self.store,self.telemetry=config,store,telemetry

    def default(self):
        c=self.config
        name=os.getenv('UPSTREAM_MODEL') or c.model
        return {'id':'default','label':'DeepSeek Flash' if name=='deepseek/deepseek-flash' else name,'gateway_model':c.model,
                'input_price':c.input_price,'output_price':c.output_price,'context_tokens':c.context_tokens,
                'output_tokens':c.output_tokens,'kind':'gateway','builtin':True}

    def list(self):
        with self.store.connect() as db:
            rows=[json.loads(r[0]) for r in db.execute('SELECT data FROM model_profiles ORDER BY rowid')]
        return [self.default(),*rows]

    def get(self, ident):
        return next((p for p in self.list() if p['id']==ident),None)

    def resolve(self, ident):
        p=self.get(ident)
        if not p:
            raise ValueError('Модель не найдена. Выберите модель в настройках чата.')
        return replace(self.config,model=p['gateway_model'],input_price=p['input_price'],output_price=p['output_price'],
                       context_tokens=p['context_tokens'],output_tokens=p['output_tokens'])

    def management(self, path, data=None):
        base=self.config.gateway_url.rstrip('/').removesuffix('/v1')
        request=urllib.request.Request(base+path,json.dumps(data).encode() if data is not None else None,
            {'Content-Type':'application/json','Authorization':'Bearer '+self.config.gateway_key})
        try:
            with safe_open(request,timeout=30) as response:
                return read_json(response)
        except Exception:
            # Proxy exceptions can echo credential-bearing request bodies. Never forward them.
            raise RuntimeError('Шлюз не принял настройку. Для своего API нужны PostgreSQL и STORE_MODEL_IN_DB; проверьте доступность шлюза и параметры.') from None

    def available(self):
        result=self.management('/v1/models')
        return sorted({m['id'] for m in result.get('data',[]) if isinstance(m.get('id'),str)})

    def add(self,data):
        label=data.get('label','')
        if not isinstance(label,str) or not 1<=len(label.strip())<=80:
            raise ValueError('Название модели: 1–80 символов')
        kind=data.get('kind','gateway')
        if kind not in {'gateway','upstream'}:
            raise ValueError('Неизвестный тип подключения')
        profile={'id':uuid.uuid4().hex,'label':label.strip(),'kind':kind,'builtin':False}
        for field in ('input_price','output_price'):
            value=data.get(field)
            if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value) or value<0:
                raise ValueError('Тарифы должны быть неотрицательными числами USD за миллион токенов')
            profile[field]=value
        for field,default,low,high in [('context_tokens',48000,8000,2000000),('output_tokens',2048,128,32000)]:
            value=data.get(field,default)
            if not isinstance(value,int) or isinstance(value,bool) or not low<=value<=high:
                raise ValueError('Некорректный лимит контекста или ответа')
            profile[field]=value
        if profile['output_tokens']>=profile['context_tokens']//2:
            raise ValueError('Лимит ответа должен быть меньше половины окна')
        model=data.get('model','')
        if not isinstance(model,str) or not re.fullmatch(r'[A-Za-z0-9_./:@-]{1,200}',model):
            raise ValueError('Укажите ID модели без пробелов')
        proxy_id=None
        if kind=='gateway':
            if model not in self.available():
                raise ValueError('Такой модели нет в списке шлюза')
            profile['gateway_model']=model
        else:
            key=data.get('api_key','')
            base=data.get('api_base','')
            if not isinstance(base,str):
                raise ValueError('Укажите адрес API')
            base=base.rstrip('/')
            p=urllib.parse.urlsplit(base)
            local=p.scheme=='http' and p.hostname in {'localhost','127.0.0.1','host.docker.internal'}
            if (not p.hostname or p.username or p.password or p.query or p.fragment
                    or (p.scheme!='https' and not local)):
                raise ValueError('API URL: HTTPS без ключа в URL; для локальной модели разрешён localhost/host.docker.internal')
            if not isinstance(key,str) or not key or len(key)>4096 or any(c in key for c in '\r\n'):
                raise ValueError('Введите API-ключ; для локального API без авторизации — local')
            if '/' not in model:
                raise ValueError('Укажите модель с провайдером LiteLLM: openai/ID, deepseek/ID, anthropic/ID и т. п.')
            alias='custom_'+profile['id']
            params={'model':model,'api_base':base,'api_key':key,'timeout':75}
            if model.startswith('deepseek/'):
                params['thinking']={'type':'disabled'}
            result=self.management('/model/new',{'model_name':alias,'litellm_params':params})
            proxy_id=result.get('model_info',{}).get('id')
            profile.update(gateway_model=alias,upstream_model=model,api_base=base,proxy_id=proxy_id)
        try:
            with self.store.connect() as db:
                db.execute('INSERT INTO model_profiles VALUES (?,?)',(profile['id'],json.dumps(profile,ensure_ascii=False)))
        except Exception:
            if proxy_id:
                self.management('/model/delete',{'id':proxy_id})
            raise
        return profile

    def delete(self,ident):
        profile=self.get(ident)
        if not profile or ident=='default':
            raise ValueError('Основную модель удалить нельзя')
        with self.store.connect() as db:
            if db.execute('SELECT 1 FROM chats WHERE model_id=?',(ident,)).fetchone() or db.execute(
                "SELECT 1 FROM task_models m JOIN tasks t ON t.id=m.task_id WHERE m.model_id=? AND t.status IN ('queued','running')",(ident,)).fetchone():
                raise ValueError('Модель используется в чатах или ожидающих задачах. Сначала выберите другую модель.')
        if profile.get('proxy_id'):
            self.management('/model/delete',{'id':profile['proxy_id']})
        with self.store.connect() as db:
            db.execute('DELETE FROM model_profiles WHERE id=?',(ident,))

    def probe(self,ident):
        gateway=Gateway(self.resolve(ident),self.store,self.telemetry)
        tool={'type':'function','function':{'name':'connection_probe','description':'Проверка соединения',
            'parameters':{'type':'object','properties':{'text':{'type':'string'}},'required':['text'],'additionalProperties':False}}}
        answer=gateway.complete([{'role':'user','content':'Для проверки вызови connection_probe с text="ok".'}],
                                [tool],purpose='model_probe',max_tokens=128)
        calls=answer.get('tool_calls') or []
        compatible=any(c.get('function',{}).get('name')=='connection_probe' for c in calls)
        return {'connected':bool(calls or answer.get('content')),'tool_calling':compatible,
                'message':'Модель отвечает, tool calling проверен.' if compatible else 'Модель отвечает, но tool calling не подтверждён.'}
