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


def schema(description, **properties):
    return {"description": description, "type": "object", "properties": {
        k.rstrip('?'): {"type": v[0], "description": v[1]} for k, v in properties.items()},
        "required": [k for k in properties if not k.endswith('?')], "additionalProperties": False}


def validate(value, spec):
    kind = spec.get('type')
    checks = {'object': lambda v: isinstance(v, dict), 'string': lambda v: isinstance(v, str),
              'integer': lambda v: isinstance(v, int) and not isinstance(v, bool),
              'number': lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
              'boolean': lambda v: isinstance(v, bool), 'array': lambda v: isinstance(v, list)}
    if kind in checks and not checks[kind](value):
        raise ValueError(f"Ожидался тип {kind}")
    if 'enum' in spec and value not in spec['enum']:
        raise ValueError("Недопустимое значение enum")
    if kind == 'object':
        for k in spec.get('required', []):
            if k not in value:
                raise ValueError(f"Отсутствует параметр {k}")
        props = spec.get('properties', {})
        for k, v in value.items():
            if k in props:
                validate(v, props[k])
            elif spec.get('additionalProperties') is False:
                raise ValueError(f"Неизвестный параметр {k}")
    if kind == 'array' and 'items' in spec:
        for item in value:
            validate(item, spec['items'])


class Tools:
    def __init__(self, config, store, telemetry):
        self.config, self.store, self.telemetry = config, store, telemetry
        self.files, self.sandbox = Files(config.root), Sandbox(config)
        self.registry, self.clients = {}, []
        self.session, self.channel = 'default', 'web'
        self.add('list_tree', schema('Иерархическое дерево workspace', **{'path?': ('string', 'Относительный путь'), 'depth?': ('integer', 'Глубина 1–8')}), self.files.tree)
        self.add('read_file', schema('Прочитать UTF-8 файл и действующие инструкции', path=('string', 'Относительный путь')), self.read_file)
        self.add('write_file', schema('Создать или перезаписать UTF-8 файл', path=('string', 'Путь'), content=('string', 'Содержимое')), self.write_file)
        self.add('edit_file', schema('Заменить единственное точное вхождение текста', path=('string', 'Путь'), old=('string', 'Искомый текст'), new=('string', 'Новый текст')), self.edit_file)
        self.add('instructions', schema('Прочитать AGENTS.md от корня до каталога; вложенные правила приоритетнее', **{'path?': ('string', 'Путь')}), self.files.instructions)
        self.add('skills_list', schema('Каталог навыков SKILL.md; прочитай выбранный навык через read_file'), self.files.skills)
        self.add('shell', schema('Выполнить команду в изолированном Docker; Linux sh или PowerShell 7', command=('string', 'Команда'), **{'shell?': ('string', 'sh или pwsh'), 'timeout?': ('integer', 'Секунды, максимум 60')}), self.sandbox.run)
        self.add('memory_save', schema('Сохранить факт в память текущего чата', text=('string', 'Факт')), lambda text: store.remember(text,self.session))
        self.add('memory_search', schema('Поиск по памяти текущего чата', query=('string', 'Запрос')), lambda query: store.recall(query,session=self.session))
        self.add('history_tool_result', schema('Прочитать прошлый результат без повторного выполнения', call_id=('string', 'original_call_id из сокращённого результата'), **{'query?': ('string', 'Ключ/слово для поиска в большом результате')}), lambda call_id, query=None: store.historical_tool_result(self.session, call_id, query))
        self.add('web_search', schema('Поиск в интернете со ссылками через настроенный поисковый сервис', query=('string', 'Запрос')), ext.search_web)
        self.add('reminder_add', schema('Создать напоминание; без зоны используется зона владельца', text=('string', 'Текст'), when=('string', 'Дата ISO 8601'), **{'interval_seconds?': ('integer', '0 = однократно, иначе период >= 60 секунд')}), self.reminder_add)
        self.add('reminders_list', schema('Просмотреть напоминания'), lambda: store.rows('reminders'))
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
        description = spec.get('description', name)
        self.registry[name] = ({'type': 'function', 'function': {'name': name, 'description': description,
            'parameters': {k: v for k, v in spec.items() if k != 'description'}}}, function)

    def connect_mcp(self):
        for server, spec in self.config.mcp_servers().items():
            if not re.fullmatch(r'[A-Za-z0-9_-]{1,20}', server):
                raise ValueError('Некорректное имя MCP сервера')
            command = spec['command']
            if not isinstance(command, list) or not command or not all(isinstance(s, str) for s in command):
                raise ValueError('MCP command должен быть непустым массивом строк')
            client = MCPClient(self.sandbox.mcp_command(command))
            self.clients.append(client)
            for tool in client.tools():
                name = 'mcp_' + server + '_' + tool['name']
                if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', name):
                    raise ValueError('MCP tool name несовместим с tool calling')
                self.add(name, {**tool['inputSchema'], 'description': tool.get('description', '')},
                    lambda _client=client, _name=tool['name'], **args: _client.call(_name, args))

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

    def call(self, name, arguments):
        with self.telemetry.span('tool', tool=name):
            try:
                definition, function = self.registry[name]
                validate(arguments, definition['function']['parameters'])
                return {'ok': True, 'result': function(**arguments)}
            except Exception as exc:
                # Avoid logging secrets or complete input/output.
                self.telemetry.log('tool_error', tool=name, error=type(exc).__name__)
                return {'ok': False, 'error': str(exc)[:1000]}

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
            n = db.execute('UPDATE reminders SET active=0 WHERE id=?', (id,)).rowcount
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
