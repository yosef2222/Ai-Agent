import datetime as dt
import copy
import json
import os
import re
import time
import uuid
from . import integrations as ext
from .files import Files
from .mcp import MCPClient
from .sandbox import Sandbox
from .security import validate, check_schema, redact_error
from .approvals import Approvals


def schema(description, **properties):
    return {"description": description, "type": "object", "properties": {
        k.rstrip('?'): {"type": v[0], "description": v[1]} for k, v in properties.items()},
        "required": [k for k in properties if not k.endswith('?')], "additionalProperties": False}




class Tools:
    def __init__(self, config, store, telemetry):
        self.config, self.store, self.telemetry = config, store, telemetry
        self.files, self.sandbox = Files(config.root), Sandbox(config)
        self.registry, self.clients = {}, []
        self.approvals = Approvals(store)
        self.session, self.channel = 'default', 'web'
        self.add('list_tree', schema('Иерархическое дерево workspace', **{'path?': ('string', 'Относительный путь'), 'depth?': ('integer', 'Глубина 1–8')}), self.files.tree)
        self.add('read_file', schema('Прочитать UTF-8 файл и действующие инструкции', path=('string', 'Относительный путь')), self.read_file)
        self.add('write_file', schema('Создать или перезаписать UTF-8 файл', path=('string', 'Путь'), content=('string', 'Содержимое')), self.write_file)
        self.add('edit_file', schema('Заменить единственное точное вхождение текста', path=('string', 'Путь'), old=('string', 'Искомый текст'), new=('string', 'Новый текст')), self.edit_file)
        self.add('instructions', schema('Прочитать AGENTS.md от корня до каталога; вложенные правила приоритетнее', **{'path?': ('string', 'Путь')}), self.files.instructions)
        self.add('skills_list', schema('Каталог навыков SKILL.md; прочитай выбранный навык через read_file'), self.files.skills)
        self.add('shell', schema('Выполнить команду в изолированном Docker; Linux sh или PowerShell 7', command=('string', 'Команда'), **{'shell?': ('string', 'sh или pwsh'), 'timeout?': ('integer', 'Секунды, максимум 60')}), self.sandbox.run)
        self.registry['shell'][0]['function']['parameters']['properties']['shell']['enum']=['sh','pwsh']
        self.add('memory_save', schema('Сохранить факт в память текущего чата', text=('string', 'Факт')), lambda text: store.remember(text,self.session))
        self.add('memory_search', schema('Поиск по памяти текущего чата', query=('string', 'Запрос')), lambda query: store.recall(query,session=self.session))
        history_spec = schema('Читать сохранённый оригинал без повторного выполнения. query — только поиск фрагмента; для полного чтения offset=0, затем next_offset до has_more=false.',
            call_id=('string', 'original_call_id из preview или tool_call_id'),
            **{'query?': ('string', 'Поиск фрагмента, несовместим с offset'),
               'offset?': ('integer', 'Смещение в символах JSON-оригинала, начиная с 0'),
               'limit?': ('integer', 'Максимум символов части, 1–2000; по умолчанию 2000')})
        history_spec['properties']['query'].update(minLength=1, maxLength=256)
        history_spec['properties']['offset']['minimum'] = 0
        history_spec['properties']['limit'].update(minimum=1, maximum=2000)
        self.add('history_tool_result', history_spec,
            lambda call_id, query=None, offset=None, limit=2000: store.historical_tool_result(self.session, call_id, query, offset, limit))
        self.add('web_search', schema('Поиск в интернете со ссылками через настроенный поисковый сервис', query=('string', 'Запрос')), ext.search_web)
        self.add('reminder_add', schema('Создать напоминание; без зоны используется зона владельца', text=('string', 'Текст'), when=('string', 'Дата ISO 8601'), **{'interval_seconds?': ('integer', '0 = однократно, иначе период >= 60 секунд')}), self.reminder_add)
        self.add('reminders_list', schema('Просмотреть напоминания текущего чата'), lambda: store.rows('reminders',self.session))
        self.add('reminder_cancel', schema('Отменить напоминание', id=('string', 'ID')), self.reminder_cancel)
        self.add('calendar_add', schema('Добавить событие в личный календарь; синхронизация через ICS', title=('string', 'Название'), start=('string', 'ISO 8601'), end=('string', 'ISO 8601'), **{'description?': ('string', 'Описание')}), self.calendar_add)
        self.add('calendar_list', schema('События личного календаря'), lambda: store.rows('calendar'))
        self.add('calendar_remote_read', schema('Прочитать существующий личный календарь через CalDAV'), ext.personal_calendar_read)
        self.add('calendar_remote_push', schema('Отправить локальное событие в личный CalDAV-календарь по запросу владельца', id=('string', 'ID локального события')), self.calendar_remote_push)
        self.add('calendar_external', schema('Чтение внешнего ICS-расписания'), ext.read_external_calendar)
        self.add('github', schema('Репозиторий GitHub: issues, pulls, commits, repo', repository=('string', 'owner/repo'), **{'kind?': ('string', 'issues, pulls, commits, repo')}), ext.github)
        product_spec = schema('Поиск и сравнение товаров: проверенные цены, валюта, наличие и ссылки. При блокировке источника возвращает ошибку, а не выдуманные цены.', query=('string', 'Товар'), **{'currency?': ('string', 'ISO 4217, например RUB'), 'in_stock_only?': ('boolean', 'Только подтверждённое наличие')})
        product_spec['properties']['max_price'] = {'type': 'number', 'description': 'Максимальная цена в указанной валюте'}
        product_spec['properties']['urls'] = {'type': 'array', 'items': {'type': 'string'}, 'maxItems': 12, 'description': 'Необязательные прямые ссылки карточек для сравнения'}
        self.add('products_search', product_spec, ext.product_search)
        if os.getenv('HOME_ASSISTANT_URL') and os.getenv('HOME_ASSISTANT_TOKEN'):
            self.add('home_devices', schema('Список ламп и выключателей Home Assistant, их ID и текущее состояние. demo=true означает виртуальный стенд.'), ext.home_devices)
            self.add('home_control', schema('Включить/выключить устройство умного дома по явному запросу владельца', domain=('string', 'light или switch'), service=('string', 'turn_on или turn_off'), entity_id=('string', 'Идентификатор')), ext.home_assistant)

    def add(self, name, spec, function):
        check_schema({k:v for k,v in spec.items() if k != 'description'})
        description = spec.get('description', name)
        self.registry[name] = ({'type': 'function', 'function': {'name': name, 'description': description,
            'parameters': {k: v for k, v in spec.items() if k != 'description'}}}, function)

    @staticmethod
    def mcp_function(client, tool_name):
        def invoke(**arguments):
            return client.call(tool_name,arguments)
        return invoke

    def connect_mcp(self):
        for server, spec in self.config.mcp_servers().items():
            if not re.fullmatch(r'[A-Za-z0-9_-]{1,20}', server):
                raise ValueError('Некорректное имя MCP сервера')
            command = spec['command']
            if not isinstance(command, list) or not command or not all(isinstance(s, str) for s in command):
                raise ValueError('MCP command должен быть непустым массивом строк')
            argv=self.sandbox.mcp_command(command)
            container=self.sandbox.containers[-1]
            client = MCPClient(argv,on_close=lambda name=container:self.sandbox.remove(name))
            self.clients.append(client)
            for tool in client.tools():
                name = 'mcp_' + server + '_' + tool['name']
                if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', name):
                    raise ValueError('MCP tool name несовместим с tool calling')
                self.add(name, {**tool['inputSchema'], 'description': tool.get('description', '')},
                    self.mcp_function(client,tool['name']))

    def definitions(self):
        definitions = copy.deepcopy([v[0] for v in self.registry.values()])
        redundant = {'Название', 'Текст', 'Факт', 'Запрос', 'Товар', 'Путь', 'Относительный путь',
                     'Содержимое', 'Описание', 'Новый текст', 'Искомый текст', 'Идентификатор',
                     'ID', 'ID локального события', 'Команда', 'owner/repo'}
        for definition in definitions:
            for prop in definition['function']['parameters'].get('properties', {}).values():
                if prop.get('description') in redundant:
                    prop.pop('description')
        return definitions

    READ_ONLY = frozenset({'list_tree','read_file','instructions','skills_list','memory_search',
        'history_tool_result','reminders_list','calendar_list','calendar_remote_read',
        'calendar_external','home_devices'})

    def call(self, name, arguments, *, owner=False):
        with self.telemetry.span('tool', tool=name):
            try:
                definition, function = self.registry[name]
                validate(arguments, definition['function']['parameters'])
                if name in {'write_file','edit_file'}:
                    self.files._parts(arguments['path'],write=True)
                if not owner and name not in self.READ_ONLY:
                    if name=='calendar_remote_push' and self.channel.startswith('telegram:'):
                        return {'ok':True,'result':self.calendar_remote_push(**arguments)}
                    payload=None
                    if name=='calendar_remote_push':
                        with self.store.connect() as db:
                            row=db.execute('SELECT * FROM calendar WHERE id=?',(arguments['id'],)).fetchone()
                        if not row: raise ValueError('Событие не найдено')
                        payload=dict(row)
                    return {'ok':True,'result':self.approvals.propose(self.session,self.channel,name,arguments,payload)}
                return {'ok': True, 'result': function(**arguments)}
            except Exception as exc:
                # Avoid logging secrets or complete input/output.
                self.telemetry.log('tool_error', tool=name, error=type(exc).__name__)
                return {'ok': False, 'error': redact_error(exc)}

    def read_file(self, path):
        return {'instructions': self.files.instructions(path), 'content': self.files.read(path)}

    def write_file(self, path, content):
        return self.files.write(path, content)

    def edit_file(self, path, old, new):
        return self.files.edit(path, old, new)

    def reminder_add(self, text, when, interval_seconds=0):
        if interval_seconds != 0 and interval_seconds < 60:
            raise ValueError('Период должен быть >= 60 секунд')
        when = ext.parse_date(when, self.config.timezone).timestamp()
        if when <= time.time():
            raise ValueError('Напоминание должно быть в будущем')
        ident = uuid.uuid4().hex
        with self.store.connect() as db:
            db.execute('INSERT INTO reminders VALUES (?,?,?,?,?,?,1)', (ident, text, when, interval_seconds, self.session, self.channel))
        return {'id': ident, 'due': when, 'timezone': self.config.timezone}

    def reminder_cancel(self, id):
        with self.store.connect() as db:
            n = db.execute('UPDATE reminders SET active=0 WHERE id=? AND session=?', (id,self.session)).rowcount
        return {'cancelled': bool(n)}

    def calendar_add(self, title, start, end, description=''):
        a, b = ext.parse_date(start, self.config.timezone), ext.parse_date(end, self.config.timezone)
        if b <= a:
            raise ValueError('Конец события должен быть позже начала')
        ident = uuid.uuid4().hex
        with self.store.connect() as db:
            db.execute('INSERT INTO calendar VALUES (?,?,?,?,?)', (ident, title, a.isoformat(), b.isoformat(), description))
        result = {'id': ident, 'calendar': '/calendar.ics'}
        if self.channel.startswith('telegram:'):
            from .calendar_confirmation import prepare
            prepare(self.store, ident, self.channel)
            result['sync'] = 'Ожидает нажатия кнопки Подтвердить в Telegram; кнопка появится автоматически.'
        return result

    def calendar_remote_push(self, id):
        if self.channel.startswith('telegram:'):
            from .calendar_confirmation import prepare
            prepare(self.store, id, self.channel)
            return {'confirmation_required': True, 'message': 'Нужна кнопка Подтвердить в Telegram; она появится автоматически. Не проси текстовое подтверждение.'}
        with self.store.connect() as db:
            event = db.execute('SELECT * FROM calendar WHERE id=?', (id,)).fetchone()
        if not event:
            raise ValueError('Событие не найдено')
        return ext.personal_calendar_push(dict(event))

    def close(self):
        for client in self.clients:
            client.close()
        self.sandbox.close()
