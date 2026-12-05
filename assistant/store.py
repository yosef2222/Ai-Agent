import hashlib
import json
import math
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager


def vector(text, size=256):
    """Local feature-hashing embedding. No external model or network required."""
    v = [0.0] * size
    words = re.findall(r"\w+", text.lower())
    for word in words:
        features = [word] + [word[i:i+3] for i in range(max(0, len(word)-2))]
        for feature in features:
            h = hashlib.sha256(feature.encode()).digest()
            v[int.from_bytes(h[:2], "big") % size] += 1 if h[2] & 1 else -1
    length = math.sqrt(sum(x*x for x in v)) or 1
    return [x / length for x in v]


class Store:
    def __init__(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        with self.connect() as db:
            db.executescript('''
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY, history TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS chats(id TEXT PRIMARY KEY, title TEXT NOT NULL,
              model_id TEXT NOT NULL DEFAULT 'default', created REAL, updated REAL);
            CREATE TABLE IF NOT EXISTS model_profiles(id TEXT PRIMARY KEY, data TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS task_models(task_id TEXT PRIMARY KEY, model_id TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS history_archives(id TEXT PRIMARY KEY, session TEXT,
              messages TEXT NOT NULL, created REAL);
            CREATE TABLE IF NOT EXISTS memories(id TEXT PRIMARY KEY, text TEXT, embedding TEXT);
            CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY, session TEXT, channel TEXT,
              prompt TEXT, status TEXT, result TEXT, created REAL);
            CREATE TABLE IF NOT EXISTS reminders(id TEXT PRIMARY KEY, text TEXT, due REAL,
              interval REAL, session TEXT, channel TEXT, active INTEGER DEFAULT 1);
            CREATE TABLE IF NOT EXISTS notifications(id TEXT PRIMARY KEY, session TEXT,
              channel TEXT, text TEXT, created REAL, delivered INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS usage(id TEXT PRIMARY KEY, model TEXT, purpose TEXT,
              input_tokens INTEGER, output_tokens INTEGER, cost REAL, created REAL);
            CREATE TABLE IF NOT EXISTS calendar(id TEXT PRIMARY KEY, title TEXT, start TEXT,
              end TEXT, description TEXT);
            CREATE TABLE IF NOT EXISTS calendar_confirmations(event_id TEXT, channel TEXT,
              event_json TEXT, status TEXT DEFAULT 'pending', message_id INTEGER,
              PRIMARY KEY(event_id, channel));
            ''')
            if 'session' not in {r[1] for r in db.execute('PRAGMA table_info(memories)')}:
                db.execute("ALTER TABLE memories ADD COLUMN session TEXT NOT NULL DEFAULT 'default'")
            db.execute("INSERT OR IGNORE INTO chats VALUES ('default','Общий чат','default',?,?)", (time.time(),time.time()))
            db.execute("INSERT OR IGNORE INTO chats SELECT id,'Диалог','default',?,? FROM sessions", (time.time(),time.time()))

    def chats(self):
        with self.connect() as db:
            return [dict(r) for r in db.execute('SELECT * FROM chats ORDER BY updated DESC')]

    def chat(self, ident):
        if not isinstance(ident,str) or not ident or len(ident)>200:
            raise ValueError('Некорректный ID чата')
        with self.connect() as db:
            row=db.execute('SELECT * FROM chats WHERE id=?',(ident,)).fetchone()
        if not row:
            raise ValueError('Чат не найден')
        return dict(row)

    def create_chat(self, title='Новый чат', model_id='default'):
        ident=uuid.uuid4().hex
        with self.connect() as db:
            db.execute('INSERT INTO chats VALUES (?,?,?,?,?)',(ident,self.chat_title(title),model_id,time.time(),time.time()))
        return self.chat(ident)

    @staticmethod
    def chat_title(title):
        if not isinstance(title,str) or not 1<=len(title.strip())<=80:
            raise ValueError('Название чата: 1–80 символов')
        return title.strip()

    def update_chat(self, ident, title=None, model_id=None):
        self.chat(ident)
        with self.connect() as db:
            if title is not None:
                db.execute('UPDATE chats SET title=? WHERE id=?',(self.chat_title(title),ident))
            if model_id is not None:
                db.execute('UPDATE chats SET model_id=? WHERE id=?',(model_id,ident))
        return self.chat(ident)
    def recover_interrupted(self):
        # Called by the exclusive backend at startup, never by readers/diagnostics.
        with self.connect() as db:
            db.execute("UPDATE tasks SET status='failed', result='Процесс остановлен во время выполнения; проверьте эффекты перед повтором.' WHERE status='running'")

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        try:
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def history(self, session):
        with self.connect() as db:
            r = db.execute("SELECT history FROM sessions WHERE id=?", (session,)).fetchone()
            return json.loads(r[0]) if r else []

    def save_history(self, session, messages):
        with self.connect() as db:
            db.execute("INSERT OR REPLACE INTO sessions VALUES (?,?)", (session, json.dumps(messages, ensure_ascii=False)))

    def archive_history(self, session, messages):
        with self.connect() as db:
            db.execute('INSERT INTO history_archives VALUES (?,?,?,?)',
                (uuid.uuid4().hex, session, json.dumps(messages, ensure_ascii=False), time.time()))

    def historical_tool_result(self, session, call_id, query=None):
        def select(result):
            text = json.dumps(result, ensure_ascii=False)
            if query:
                position = text.lower().find(query.lower())
                if position < 0:
                    return {'found': False, 'total_chars': len(text), 'query': query}
                return {'found': True, 'query': query, 'excerpt': text[max(0, position-400):position+1200], 'total_chars': len(text)}
            if len(text.encode()) > 10000:
                return {'truncated': True, 'preview': text[:1800], 'total_chars': len(text),
                        'note': 'Для нужного фрагмента вызови history_tool_result с query (слово или ключ).'}
            return result
        def find(messages):
            for message in reversed(messages):
                if message.get('role') == 'tool' and message.get('tool_call_id') == call_id:
                    return json.loads(message['content'])
            return None
        result = find(self.history(session))
        if result is not None:
            return select(result)
        with self.connect() as db:
            rows = db.execute('SELECT messages FROM history_archives WHERE session=? ORDER BY created DESC', (session,))
            for row in rows:
                result = find(json.loads(row[0]))
                if result is not None:
                    return select(result)
        raise ValueError('Результат инструмента в этой сессии не найден')

    def remember(self, text, session='default'):
        ident = uuid.uuid4().hex
        with self.connect() as db:
            db.execute("INSERT INTO memories(id,text,embedding,session) VALUES (?,?,?,?)", (ident, text, json.dumps(vector(text)), session))
        return ident

    def recall(self, query, limit=5, session='default'):
        q = vector(query)
        terms = set(re.findall(r"\w+", query.lower()))
        with self.connect() as db:
            rows = db.execute("SELECT * FROM memories WHERE session=?",(session,)).fetchall()
        ranked = []
        for row in rows:
            score = sum(a*b for a, b in zip(q, json.loads(row['embedding'])))
            score += .2 * len(terms & set(re.findall(r"\w+", row['text'].lower()))) / max(1, len(terms))
            ranked.append({"id": row['id'], "text": row['text'], "score": round(score, 4)})
        return sorted((r for r in ranked if r['score'] > .1), key=lambda r: r['score'], reverse=True)[:limit]

    def enqueue(self, session, prompt, channel="web", model_id=None):
        ident = uuid.uuid4().hex
        with self.connect() as db:
            chat=db.execute('SELECT model_id FROM chats WHERE id=?',(session,)).fetchone()
            if not chat:
                raise ValueError('Чат не найден')
            db.execute("INSERT INTO tasks VALUES (?,?,?,?,?,?,?)", (ident, session, channel, prompt, "queued", "", time.time()))
            db.execute('INSERT INTO task_models VALUES (?,?)',(ident,model_id or chat['model_id']))
            db.execute('UPDATE chats SET updated=? WHERE id=?',(time.time(),session))
        return ident

    def task_model(self, task_id):
        with self.connect() as db:
            row=db.execute('SELECT model_id FROM task_models WHERE task_id=?',(task_id,)).fetchone()
        return row[0] if row else 'default'

    def claim(self):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM tasks WHERE status='queued' ORDER BY created LIMIT 1").fetchone()
            if row:
                db.execute("UPDATE tasks SET status='running' WHERE id=?", (row['id'],))
                return dict(row)

    def finish(self, ident, result, failed=False):
        with self.connect() as db:
            db.execute("UPDATE tasks SET status=?,result=? WHERE id=?", ("failed" if failed else "done", result, ident))

    def rows(self, table, session=None):
        if table not in {"tasks", "reminders", "notifications", "usage", "calendar"}:
            raise ValueError("Unknown table")
        with self.connect() as db:
            if session is not None and table in {'tasks','reminders','notifications'}:
                return [dict(r) for r in db.execute(f'SELECT * FROM {table} WHERE session=? ORDER BY rowid DESC LIMIT 200',(session,))]
            return [dict(r) for r in db.execute(f"SELECT * FROM {table} ORDER BY rowid DESC LIMIT 200")]

    def notify_due(self, now=None):
        now = time.time() if now is None else now
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            for r in db.execute("SELECT * FROM reminders WHERE active=1 AND due<=?", (now,)).fetchall():
                db.execute("INSERT INTO notifications VALUES (?,?,?,?,?,0)", (uuid.uuid4().hex, r['session'], r['channel'], r['text'], now))
                if r['interval']:
                    due = r['due'] + (int((now-r['due'])/r['interval'])+1)*r['interval']
                    db.execute("UPDATE reminders SET due=? WHERE id=?", (due, r['id']))
                else:
                    db.execute("UPDATE reminders SET active=0 WHERE id=?", (r['id'],))

    def spend(self):
        with self.connect() as db:
            return db.execute("SELECT coalesce(sum(cost),0) FROM usage").fetchone()[0]

    def usage_totals(self):
        with self.connect() as db:
            row = db.execute('SELECT coalesce(sum(input_tokens),0), coalesce(sum(output_tokens),0), count(*) FROM usage').fetchone()
        return {'input_tokens': row[0], 'output_tokens': row[1], 'calls': row[2]}
