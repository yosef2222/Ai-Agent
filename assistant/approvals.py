"""Durable exact-action approvals, consumed atomically before an external effect."""
import json
import time
import uuid


def canonical(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)


class Approvals:
    def __init__(self, store):
        self.store=store
        with store.connect() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS action_approvals(
                id TEXT PRIMARY KEY, session TEXT NOT NULL, channel TEXT NOT NULL,
                tool TEXT NOT NULL, arguments TEXT NOT NULL, payload TEXT NOT NULL,
                status TEXT NOT NULL, created REAL NOT NULL, expires REAL NOT NULL,
                message_id INTEGER, result TEXT)''')

    def propose(self, session, channel, tool, arguments, payload=None):
        args, data=canonical(arguments),canonical(payload)
        if len(args.encode())+len(data.encode())>160_000: raise ValueError('Операция слишком большая')
        now=time.time()
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute("UPDATE action_approvals SET status='expired' WHERE status='pending' AND expires<=?",(now,))
            row=db.execute("SELECT id FROM action_approvals WHERE session=? AND channel=? AND tool=? AND arguments=? AND payload=? AND status='pending'",(session,channel,tool,args,data)).fetchone()
            if row: ident=row['id']
            else:
                if db.execute("SELECT COUNT(*) FROM action_approvals WHERE status='pending'").fetchone()[0]>=50:
                    raise RuntimeError('Слишком много ожидающих подтверждений')
                ident=uuid.uuid4().hex
                db.execute('INSERT INTO action_approvals VALUES (?,?,?,?,?,?,\'pending\',?,?,NULL,NULL)',(ident,session,channel,tool,args,data,now,now+600))
        return {'confirmation_required':True,'approval_id':ident,
                'message':'Операция не выполнена. Подтвердите её в интерфейсе, /approve ID или кнопкой Telegram. Срок — 10 минут.'}

    def pending(self, session=None):
        now=time.time()
        with self.store.connect() as db:
            rows=db.execute("SELECT * FROM action_approvals WHERE status='pending' AND expires>?"+(' AND session=?' if session else '')+' ORDER BY created LIMIT 50',(now,session) if session else (now,)).fetchall()
        return [{**dict(r),'arguments':json.loads(r['arguments']),'payload':json.loads(r['payload'])} for r in rows]

    def consume(self, ident, session, accept, channel=None, message_id=None):
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT * FROM action_approvals WHERE id=? AND session=?',(ident,session)).fetchone()
            if not row or row['status']!='pending' or row['expires']<=time.time():
                raise ValueError('Подтверждение отсутствует, истекло или уже использовано')
            if channel is not None and (row['channel']!=channel or row['message_id']!=message_id):
                raise ValueError('Подтверждение принадлежит другому сообщению')
            db.execute('UPDATE action_approvals SET status=? WHERE id=?',('executing' if accept else 'cancelled',ident))
            return {**dict(row),'arguments':json.loads(row['arguments']),'payload':json.loads(row['payload'])}

    def finish(self, ident, result):
        with self.store.connect() as db:
            db.execute('UPDATE action_approvals SET status=?,result=? WHERE id=?',('done' if result.get('ok') else 'failed',canonical(result),ident))
