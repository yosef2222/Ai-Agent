"""Explicit slash commands use the backend queue; ordinary text uses the LLM."""
import getpass
import json
import shlex
import time
import urllib.parse


HELP = {
    'approvals': '/approvals — точные параметры ожидающих операций; /approve ID или /reject ID',
    'approve': '/approve ID — однократно выполнить ранее показанную операцию',
    'reject': '/reject ID — отменить ожидающую операцию',
    'help': '/help [команда] — справка; Tab дополняет команды, если доступен readline',
    'skills': '/skills [имя] — каталог навыков или чтение SKILL.md выбранного навыка',
    'skill': '/skill ИМЯ — прочитать конкретный SKILL.md',
    'mcp': '/mcp [СЕРВЕР] | /mcp call СЕРВЕР ИНСТРУМЕНТ {JSON} — серверы и их инструменты',
    'tools': '/tools [ИМЯ] — каталог инструментов и JSON-параметры',
    'tool': '/tool ИМЯ {JSON} — выполнить любой зарегистрированный инструмент без LLM',
    'instructions': '/instructions [ПУТЬ] — действующие AGENTS.md от корня до каталога',
    'tree': '/tree [ПУТЬ] [ГЛУБИНА] — дерево workspace; пути с пробелами берите в кавычки',
    'read': '/read ПУТЬ — прочитать файл',
    'write': '/write {"path":"notes.txt","content":"Текст\\n"} — записать файл',
    'edit': '/edit {"path":"notes.txt","old":"Текст","new":"План"} — точная замена',
    'shell': '/shell КОМАНДА — Linux sh только в Docker-песочнице',
    'pwsh': '/pwsh КОМАНДА — PowerShell 7 только в Docker-песочнице',
    'search': '/search ЗАПРОС — поиск в интернете',
    'memory': '/memory save ТЕКСТ | /memory search ЗАПРОС — память текущего чата',
    'calendar': '/calendar [list|remote|external] | /calendar add {JSON} | /calendar push ID — локальный/CalDAV/внешний календарь',
    'reminders': '/reminders | /reminders add {"text":"Сдача","when":"2026-12-10T09:00:00+07:00"} | /reminders cancel ID',
    'github': '/github OWNER/REPO [repo|issues|pulls|commits] — чтение GitHub',
    'products': '/products ЗАПРОС | /products {"query":"9780135957059","currency":"EUR","in_stock_only":true}',
    'home': '/home | /home on ENTITY_ID | /home off ENTITY_ID — список и управление light/switch',
    'chats': '/chats — список чатов и их ID',
    'new': '/new [НАЗВАНИЕ] — создать отдельный чат и перейти в него',
    'chat': '/chat [ID ИЛИ НАЗВАНИЕ] — текущий чат или переключение',
    'rename': '/rename НАЗВАНИЕ — переименовать текущий чат',
    'models': '/models [available|add|test ID|delete ID] — модели; add: скрытый ввод ключа, test: запрос к модели с тарификацией',
    'model': '/model [ID ИЛИ НАЗВАНИЕ] — показать/выбрать модель для новых задач чата',
    'tasks': '/tasks [ID] — задачи текущего чата или результат одной задачи',
    'history': '/history [ЧИСЛО] — последние текстовые сообщения текущего чата',
    'notifications': '/notifications — входящие уведомления текущего чата',
    'usage': '/usage — общий бюджет, расход и токены всех моделей',
    'status': '/status — режим, чат, модель и подключение к backend',
    'context': '/context — размер контекста, память и архивы текущего чата',
    'compact': '/compact — сводка старых ходов через выбранную модель (расходует токены)',
    'doctor': '/doctor [live] — настройки; live проверяет внешние сервисы и LLM (возможна тарификация)',
    'clear': '/clear — очистить только экран терминала; история остаётся',
    'exit': '/exit или /quit — выйти из CLI, backend продолжает работать',
}
ALIASES = {'quit':'exit','?':'help','ls':'tree','cat':'read','agents':'instructions','remind':'reminders'}


class Commands:
    def __init__(self, request, ui, session='default'):
        self.request,self.ui,self.session=request,ui,session

    def show(self,value):
        self.ui.result(value if isinstance(value,str) else json.dumps(value,ensure_ascii=False,indent=2))

    def state(self):
        return self.request('/api/state?session='+urllib.parse.quote(self.session,safe=''))

    @staticmethod
    def object(text):
        try:
            value=json.loads(text)
        except ValueError:
            raise ValueError('Ожидался JSON-объект, например {"path":"notes.txt"}. /help показывает примеры.') from None
        if not isinstance(value,dict):
            raise ValueError('Аргументы должны быть JSON-объектом')
        return value

    @staticmethod
    def required(text,usage):
        if not text.strip():raise ValueError(usage)
        return text.strip()

    @staticmethod
    def resolve(rows,value,label_key='title'):
        exact=[r for r in rows if r['id']==value]
        if exact:return exact[0]
        matches=[r for r in rows if r[label_key].casefold()==value.casefold() or r['id'].startswith(value)]
        if len(matches)!=1:raise ValueError('Не найдено однозначного совпадения. Используйте полный ID из списка.')
        return matches[0]

    def wait(self,ident):
        self.ui.task(ident)
        while True:
            self.ui.waiting()
            result=self.request('/api/tasks/'+ident)
            if result['status'] in {'done','failed'}:
                self.ui.result(result['result'],failed=result['status']=='failed')
                return
            time.sleep(.3)

    def enqueue(self,kind,prompt,**data):
        result=self.request('/api/commands',{'session':self.session,'kind':kind,'prompt':prompt,**data})
        self.wait(result['id'])

    def tool(self,name,arguments,prompt):
        self.enqueue('tool',prompt,name=name,arguments=arguments)

    def capabilities(self):
        return self.request('/api/capabilities')

    def add_model(self):
        # Credentials never become slash-command text or conversation messages.
        label=input('Название модели: ').strip()
        mode=input('Подключение: 1 — свой API, 2 — уже есть в шлюзе [1]: ').strip() or '1'
        if mode not in {'1','2'}:raise ValueError('Выберите 1 или 2')
        data={'label':label,'kind':'upstream' if mode=='1' else 'gateway'}
        data['model']=input('ID модели (для своего API: provider/model): ').strip()
        if mode=='1':
            data['api_base']=input('Адрес API (HTTPS; локальный — host.docker.internal): ').strip()
            data['api_key']=getpass.getpass('API-ключ (скрытый ввод): ').strip()
        try:
            data['input_price']=float(input('Вход: USD за миллион токенов: '))
            data['output_price']=float(input('Выход: USD за миллион токенов: '))
            data['context_tokens']=int(input('Рабочее окно [48000]: ').strip() or '48000')
            data['output_tokens']=int(input('Лимит ответа [2048]: ').strip() or '2048')
            profile=self.request('/api/models',data)
        finally:
            data.pop('api_key',None)
        self.show('Добавлена модель '+profile['label']+'\nID: '+profile['id']+
                  '\n/model '+profile['id']+' — выбрать; /models test '+profile['id']+' — проверить.')

    def handle(self,line):
        line=line.strip()
        if not line:return True
        if not line.startswith('/'):
            result=self.request('/api/tasks',{'prompt':line,'session':self.session,'channel':'cli'})
            self.wait(result['id']);return True
        head,_,rest=line.partition(' ')
        command=ALIASES.get(head[1:].lower(),head[1:].lower());rest=rest.strip()
        if command=='exit':return False
        if command=='help':
            if rest:
                name=ALIASES.get(rest.lstrip('/'),rest.lstrip('/'))
                if name not in HELP:raise ValueError('Такой команды нет. Используйте /help.')
                self.show(HELP[name])
            else:
                self.show('Команды AI TSU\n\n'+'\n'.join(HELP.values())+
                    '\n\nПросмотр каталогов и состояния не вызывает LLM. /tool и инструментальные команды выполняются явно через очередь.\nОбычный текст отправляется модели. Файлы/календарь/устройства общие, история и память разделены по чатам.')
        elif command=='approvals':
            self.show(self.state().get('approvals',[]))
        elif command in {'approve','reject'}:
            ident=self.required(rest,HELP[command])
            # Always display the persisted parameters before a direct owner decision.
            pending=self.state().get('approvals',[])
            row=next((r for r in pending if r['id']==ident),None)
            if not row: raise ValueError('Подтверждение не найдено; используйте /approvals')
            self.show({'tool':row['tool'],'arguments':row['arguments'],'payload':row.get('payload')})
            self.show(self.request('/api/approvals',{'id':ident,'session':self.session,'accept':command=='approve'}))
        elif command=='clear':
            if self.ui.terminal:print('\033[2J\033[H',end='',flush=True)
        elif command in {'skills','skill'}:
            skills=self.capabilities()['skills']
            if rest or command=='skill':
                value=self.required(rest,HELP['skill'])
                matches=[s for s in skills if value in {s['name'],s['path']}]
                if len(matches)!=1:raise ValueError('Навык не найден однозначно. Используйте /skills.')
                self.tool('read_file',{'path':matches[0]['path']},line)
            else:self.show('\n'.join(s['name']+' — '+s['description']+'\n  '+s['path'] for s in skills) or 'Навыки не найдены в workspace/.skills/*/SKILL.md.')
        elif command=='mcp':
            if rest.startswith('call '):
                parts=rest.split(maxsplit=3)
                if len(parts)<3:raise ValueError(HELP['mcp'])
                server,name=parts[1:3];arguments=self.object(parts[3] if len(parts)==4 else '{}')
                servers=self.capabilities()['mcp']
                selected=next((s for s in servers if s['name']==server),None)
                full=name if name.startswith('mcp_'+server+'_') else 'mcp_'+server+'_'+name
                if not selected or full not in selected['tools']:raise ValueError('MCP-инструмент не найден. Используйте /mcp '+server)
                self.tool(full,arguments,line)
            else:
                servers=self.capabilities()['mcp'];name='' if rest in {'','list'} else rest
                if name:servers=[s for s in servers if s['name']==name]
                self.show('\n\n'.join(s['name']+(' — процесс запущен' if s['running'] else ' — процесс остановлен')+'\n  '+'\n  '.join(s['tools']) for s in servers) or 'MCP-серверы не найдены. Проверьте конфигурацию backend.')
        elif command=='tools':
            tools=self.capabilities()['tools']
            if rest:
                item=next((t['function'] for t in tools if t['function']['name']==rest),None)
                if not item:raise ValueError('Инструмент не найден')
                self.show(item)
            else:self.show('\n'.join(t['function']['name']+' — '+t['function'].get('description','') for t in tools))
        elif command=='tool':
            name,_,raw=rest.partition(' ');self.required(name,HELP['tool'])
            self.tool(name,self.object(raw or '{}'),line)
        elif command in {'tree','read','instructions'}:
            parts=shlex.split(rest)
            if command=='read' and len(parts)!=1:raise ValueError(HELP['read'])
            if len(parts)>(2 if command=='tree' else 1):raise ValueError(HELP[command])
            arguments={'path':parts[0] if parts else '.'}
            if command=='tree' and len(parts)==2:arguments['depth']=int(parts[1])
            self.tool({'tree':'list_tree','read':'read_file','instructions':'instructions'}[command],arguments,line)
        elif command in {'write','edit'}:
            self.tool(command+'_file',self.object(rest),line)
        elif command in {'shell','pwsh'}:
            self.tool('shell',{'command':self.required(rest,HELP[command]),'shell':'pwsh' if command=='pwsh' else 'sh'},line)
        elif command=='search':self.tool('web_search',{'query':self.required(rest,HELP['search'])},line)
        elif command=='memory':
            action,_,text=rest.partition(' ')
            if action not in {'save','search'}:raise ValueError(HELP['memory'])
            self.tool('memory_'+action,{'text' if action=='save' else 'query':self.required(text,HELP['memory'])},line)
        elif command=='calendar':
            action,_,text=rest.partition(' ');action=action or 'list'
            names={'list':'calendar_list','remote':'calendar_remote_read','external':'calendar_external','add':'calendar_add','push':'calendar_remote_push'}
            if action not in names:raise ValueError(HELP['calendar'])
            arguments=self.object(text) if action=='add' else {'id':self.required(text,HELP['calendar'])} if action=='push' else {}
            if action not in {'add','push'} and text:raise ValueError(HELP['calendar'])
            self.tool(names[action],arguments,line)
        elif command=='reminders':
            action,_,text=rest.partition(' ');action=action or 'list'
            if action not in {'list','add','cancel'}:raise ValueError(HELP['reminders'])
            args=self.object(text) if action=='add' else {'id':self.required(text,HELP['reminders'])} if action=='cancel' else {}
            self.tool({'list':'reminders_list','add':'reminder_add','cancel':'reminder_cancel'}[action],args,line)
        elif command=='github':
            parts=shlex.split(rest)
            if not 1<=len(parts)<=2:raise ValueError(HELP['github'])
            self.tool('github',{'repository':parts[0],'kind':parts[1] if len(parts)==2 else 'repo'},line)
        elif command=='products':self.tool('products_search',self.object(rest) if rest.startswith('{') else {'query':self.required(rest,HELP['products'])},line)
        elif command=='home':
            parts=rest.split()
            if not parts:self.tool('home_devices',{},line)
            else:
                if len(parts)!=2 or parts[0] not in {'on','off'}:raise ValueError(HELP['home'])
                self.tool('home_control',{'domain':parts[1].split('.')[0],'service':'turn_'+parts[0],'entity_id':parts[1]},line)
        elif command in {'chats','chat','new','rename'}:
            if command=='new':
                chat=self.request('/api/chats',{'title':rest or 'Новый чат','model_id':self.state()['chat']['model_id']})
                self.session=chat['id'];self.show('Создан чат '+chat['title']+'\nID: '+self.session)
            elif command=='rename':self.show(self.request('/api/chats/'+self.session,{'title':self.required(rest,HELP['rename'])}))
            else:
                state=self.state()
                if command=='chats':self.show('\n'.join(('→ ' if c['id']==self.session else '  ')+c['id']+'  '+c['title'] for c in state['chats']))
                elif not rest:self.show(state['chat'])
                else:
                    chat=self.resolve(state['chats'],rest);self.session=chat['id'];self.show('Открыт чат '+chat['title']+'\nID: '+self.session)
        elif command in {'models','model'}:
            if command=='models' and rest=='add':self.add_model()
            elif command=='models' and rest=='available':self.show(self.request('/api/models/available'))
            else:
                state=self.state();models=state['models']
                if command=='model' and rest:
                    profile=self.resolve(models,rest,'label');self.show(self.request('/api/chats/'+self.session,{'model_id':profile['id']}))
                elif command=='model':self.show(next(m for m in models if m['id']==state['chat']['model_id']))
                elif not rest:self.show('\n'.join(('→ ' if m['id']==state['chat']['model_id'] else '  ')+m['id']+'  '+m['label']+'  $'+str(m['input_price'])+' / $'+str(m['output_price'])+' за 1 млн' for m in models))
                else:
                    action,_,value=rest.partition(' ')
                    if action not in {'test','delete'} or not value:raise ValueError(HELP['models'])
                    profile=self.resolve(models,value,'label');self.show(self.request('/api/models/'+profile['id']+'/'+action,{}))
        elif command=='context':self.show(self.request('/api/context?session='+urllib.parse.quote(self.session,safe='')))
        elif command=='compact':
            if rest:raise ValueError(HELP['compact'])
            self.enqueue('compact',line)
        elif command=='doctor':
            if rest not in {'','live'}:raise ValueError(HELP['doctor'])
            self.enqueue('doctor',line,live=rest=='live')
        elif command in {'tasks','history','notifications','usage','status'}:
            state=self.state()
            if command=='tasks':
                if rest:
                    task=self.resolve([dict(t,title=t['prompt']) for t in state['tasks']],rest);self.show(self.request('/api/tasks/'+task['id']))
                else:self.show('\n'.join(t['id']+'  '+t['status']+'  '+t['prompt'][:90] for t in state['tasks']) or 'В этом чате задач пока нет.')
            elif command=='history':
                limit=int(rest) if rest else 10
                if not 1<=limit<=200:raise ValueError('Количество сообщений: 1–200')
                messages=[m for m in state['history'] if m['role'] in {'user','assistant'} and m.get('content')]
                self.show('\n\n'.join(('Вы: ' if m['role']=='user' else 'Ассистент: ')+m['content'] for m in messages[-limit:]) or 'История этого чата пуста.')
            elif command=='notifications':self.show(state.get('notifications',[]) or 'Новых уведомлений нет.')
            elif command=='usage':self.show({'spend_usd':state['spend'],'budget_usd':state['budget'],**state['totals']})
            else:self.show({'chat':state['chat'],'model':state['model_label'],'mode':'DEMO' if state['demo'] else 'LLM','timezone':state['timezone']})
        else:raise ValueError('Неизвестная команда /'+command+'. Используйте /help; обычный текст отправляется без слеша.')
        return True


def enable_completion():
    try:
        import readline
        words=sorted('/'+name for name in {*HELP,*ALIASES})
        readline.set_completer_delims(' \t\n')
        readline.set_completer(lambda text,state: next(iter([w for w in words if w.startswith(text)][state:state+1]),None))
        readline.parse_and_bind('bind ^I rl_complete' if 'libedit' in (readline.__doc__ or '') else 'tab: complete')
    except (ImportError,RuntimeError):
        pass
