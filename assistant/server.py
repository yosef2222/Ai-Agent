import hmac
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from .integrations import calendar_ics, fetch


class Service:
    def __init__(self, agent):
        self.agent, self.stop = agent, threading.Event()
        self.threads = []

    def start(self):
        self.agent.store.recover_interrupted()
        for target in (self.work, self.schedule, self.telegram):
            thread = threading.Thread(target=target, daemon=True)
            thread.start()
            self.threads.append(thread)

    def work(self):
        while not self.stop.is_set():
            task = self.agent.store.claim()
            if not task:
                self.stop.wait(.2)
                continue
            try:
                answer = self.agent.run(task['prompt'], task['session'], task['channel'],
                                        model_id=self.agent.store.task_model(task['id']))
                self.agent.store.finish(task['id'], answer)
            except Exception as exc:
                answer = str(exc)
                self.agent.store.finish(task['id'], answer, failed=True)
            if task['channel'].startswith('telegram:'):
                # Persist outgoing delivery, retry independently of execution.
                import uuid
                with self.agent.store.connect() as db:
                    db.execute('INSERT INTO notifications VALUES (?,?,?,?,?,0)',
                        (uuid.uuid4().hex, task['session'], task['channel'], answer, time.time()))

    def schedule(self):
        while not self.stop.is_set():
            try:
                self.agent.store.notify_due()
            except Exception as exc:
                self.agent.telemetry.log('scheduler_error', error=type(exc).__name__)
            self.stop.wait(1)

    def telegram_call(self, method, data):
        from .telegram import request
        return request(os.environ['TELEGRAM_BOT_TOKEN'], method, data)

    def accept_telegram_update(self, update, owner):
        if 'callback_query' in update:
            from .calendar_confirmation import handle
            handle(self.agent.store, update['callback_query'], owner, self.telegram_call)
            return
        from .telegram import owner_message
        message = owner_message(update, owner)
        if not message:
            return
        text = message['text'].strip()
        if not text:
            return
        if len(text) > 16000:
            self.telegram_notice(message['chat']['id'], 'Сообщение слишком длинное. Отправьте до 16000 символов.')
        elif text.split()[0].split('@')[0] in {'/start', '/help'}:
            self.telegram_notice(message['chat']['id'], 'Ассистент подключён. Пишите задачу обычным текстом: сообщения обрабатывает DeepSeek. История общая с веб-чатом и CLI. Можно создавать напоминания, читать календарь и работать с файлами.')
        else:
            self.agent.store.enqueue('default', text, 'telegram:' + str(message['chat']['id']))

    def telegram_notice(self, chat_id, text):
        import uuid
        with self.agent.store.connect() as db:
            db.execute('INSERT INTO notifications VALUES (?,?,?,?,?,0)',
                (uuid.uuid4().hex, 'default', 'telegram:' + str(chat_id), text, time.time()))

    def telegram(self):
        if not os.getenv('TELEGRAM_BOT_TOKEN') or not os.getenv('TELEGRAM_OWNER_ID'):
            return
        offset_file = self.agent.config.state / 'telegram-offset'
        offset = int(offset_file.read_text()) if offset_file.exists() else 0
        owner = os.environ['TELEGRAM_OWNER_ID']
        while not self.stop.is_set():
            try:
                for update in self.telegram_call('getUpdates', {'offset': offset, 'timeout': 5, 'allowed_updates': ['message', 'callback_query']}):
                    self.accept_telegram_update(update, owner)
                    offset = update['update_id'] + 1
                    offset_file.write_text(str(offset))
                with self.agent.store.connect() as db:
                    pending = [dict(row) for row in db.execute("SELECT * FROM notifications WHERE delivered=0 AND channel LIKE 'telegram:%' ORDER BY created LIMIT 200")]
                for note in pending:
                    if note['channel'] == 'telegram:' + str(owner):
                        text = note['text']
                        for start in range(0, len(text), 3500):
                            self.telegram_call('sendMessage', {'chat_id': note['channel'].split(':')[1], 'text': text[start:start+3500]})
                        with self.agent.store.connect() as db:
                            db.execute('UPDATE notifications SET delivered=1 WHERE id=?', (note['id'],))
                from .calendar_confirmation import deliver
                deliver(self.agent.store, owner, self.telegram_call)
            except Exception as exc:
                self.agent.telemetry.log('telegram_error', error=type(exc).__name__)
                self.stop.wait(5)


def serve(agent, host='127.0.0.1', port=8765):
    if host not in {'localhost', '127.0.0.1', '::1'} and not agent.config.api_token:
        raise ValueError('Для внешнего доступа задайте AGENT_API_TOKEN')
    service = Service(agent)
    static = Path(__file__).with_name('static')
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def respond(self, value, code=200, kind='application/json; charset=utf-8'):
            body = json.dumps(value, ensure_ascii=False).encode() if kind.startswith('application/json') else value
            self.send_response(code)
            self.send_header('Content-Type', kind)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Security-Policy', "default-src 'self'; style-src 'self'; script-src 'self'; connect-src 'self'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(body)

        def authorized(self):
            # Block DNS rebinding and cross-origin browser requests.
            host_header = self.headers.get('Host', '')
            allowed = {f'{host}:{port}', f'localhost:{port}', f'127.0.0.1:{port}'}
            if host_header not in allowed:
                return False
            origin = self.headers.get('Origin')
            if origin and origin not in {'http://' + h for h in allowed}:
                return False
            token = agent.config.api_token
            return not token or hmac.compare_digest(self.headers.get('Authorization', ''), 'Bearer ' + token)

        def do_GET(self):
            path = urllib.parse.urlparse(self.path).path
            if path in {'/', '/app.js', '/style.css'}:
                asset = {'/': ('index.html', 'text/html; charset=utf-8'), '/app.js': ('app.js', 'text/javascript; charset=utf-8'), '/style.css': ('style.css', 'text/css; charset=utf-8')}[path]
                self.respond((static / asset[0]).read_bytes(), kind=asset[1])
                return
            if not self.authorized():
                self.respond({'error': 'Доступ запрещён: проверьте токен'}, 401)
                return
            if path == '/api/state':
                store = agent.store
                session=urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get('session',['default'])[0]
                try:
                    chat=store.chat(session)
                except ValueError:
                    self.respond({'error':'Чат не найден'},404)
                    return
                model=agent.models.get(chat['model_id']) or agent.models.default()
                self.respond({'demo': agent.config.demo, 'model': model['gateway_model'],
                    'model_label': model['label'], 'timezone': agent.config.timezone,
                    'chat':chat,'chats':store.chats(),'models':agent.models.list(),
                    'history': store.history(session), 'tasks': store.rows('tasks',session),
                    'notifications': store.rows('notifications',session), 'reminders': store.rows('reminders',session),
                    'usage': store.rows('usage'), 'totals': store.usage_totals(), 'spend': store.spend(), 'budget': agent.config.budget})
            elif path == '/api/models/available':
                try:
                    self.respond({'models':agent.models.available()})
                except RuntimeError as exc:
                    self.respond({'error':str(exc)},502)
            elif path.startswith('/api/tasks/'):
                ident = path.rsplit('/', 1)[-1]
                with agent.store.connect() as db:
                    task = db.execute('SELECT * FROM tasks WHERE id=?', (ident,)).fetchone()
                self.respond(dict(task) if task else {'error': 'Задача не найдена'}, 200 if task else 404)
            elif path == '/calendar.ics':
                self.respond(calendar_ics(agent.store.rows('calendar')).encode(), kind='text/calendar; charset=utf-8')
            else:
                self.respond({'error': 'Не найдено'}, 404)

        def do_POST(self):
            if not self.authorized():
                self.respond({'error': 'Доступ запрещён'}, 401)
                return
            try:
                size = int(self.headers.get('Content-Length', '0'))
                if not 0 < size <= 100000:
                    raise ValueError('Некорректный размер запроса')
                data = json.loads(self.rfile.read(size))
                if not isinstance(data,dict):
                    raise ValueError('Ожидался JSON-объект')
                if self.path == '/api/chats':
                    model_id=data.get('model_id','default')
                    if not agent.models.get(model_id):
                        raise ValueError('Модель не найдена')
                    self.respond(agent.store.create_chat(data.get('title','Новый чат'),model_id),201)
                    return
                if self.path.startswith('/api/chats/'):
                    ident=self.path.rsplit('/',1)[-1]
                    if 'model_id' in data and not agent.models.get(data['model_id']):
                        raise ValueError('Модель не найдена')
                    self.respond(agent.store.update_chat(ident,title=data.get('title'),model_id=data.get('model_id')))
                    return
                if self.path == '/api/models':
                    self.respond(agent.models.add(data),201)
                    return
                if self.path.startswith('/api/models/'):
                    parts=self.path.strip('/').split('/')
                    if len(parts)==4 and parts[-1]=='test':
                        self.respond(agent.models.probe(parts[-2]))
                        return
                    if len(parts)==4 and parts[-1]=='delete':
                        agent.models.delete(parts[-2]);self.respond({'deleted':True})
                        return
                if self.path != '/api/tasks':
                    self.respond({'error':'Не найдено'},404)
                    return
                prompt = data['prompt']
                if not isinstance(prompt, str) or not 1 <= len(prompt.strip()) <= 16000:
                    raise ValueError('Сообщение: 1–16000 символов')
                session=data.get('session','default')
                chat=agent.store.chat(session)
                if not agent.models.get(chat['model_id']):
                    raise ValueError('Выберите доступную модель')
                ident = agent.store.enqueue(session, prompt, 'web')
                self.respond({'id': ident, 'status': 'queued'}, 202)
            except (ValueError, KeyError, TypeError) as exc:
                self.respond({'error': str(exc)}, 400)
            except RuntimeError as exc:
                self.respond({'error':str(exc)},502)

    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    service.start()
    print(f'Ассистент: http://{host}:{port} | {"DEMO" if agent.config.demo else agent.config.model}', flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        service.stop.set()
        server.server_close()
        for thread in service.threads:
            thread.join(timeout=2)
        agent.close()
