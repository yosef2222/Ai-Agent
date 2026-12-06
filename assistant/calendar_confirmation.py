"""Durable, owner-only Telegram approval of an exact CalDAV event snapshot."""
import json
import time
from . import integrations


def prepare(store, event_id, channel):
    with store.connect() as db:
        event = db.execute('SELECT * FROM calendar WHERE id=?', (event_id,)).fetchone()
        if not event:
            raise ValueError('Событие не найдено')
        db.execute('INSERT OR IGNORE INTO calendar_confirmations(event_id,channel,event_json,expires) VALUES (?,?,?,?)',
                   (event_id, channel, json.dumps(dict(event), ensure_ascii=False), time.time()+600))
        db.execute("UPDATE calendar_confirmations SET event_json=?,status='pending',message_id=NULL,expires=? WHERE event_id=? AND channel=? AND status='pending' AND expires<=?",
            (json.dumps(dict(event),ensure_ascii=False),time.time()+600,event_id,channel,time.time()))


def deliver(store, owner, call):
    channel = 'telegram:' + str(owner)
    with store.connect() as db:
        rows = db.execute("SELECT * FROM calendar_confirmations WHERE channel=? AND status='pending' AND message_id IS NULL AND expires>?", (channel,time.time())).fetchall()
    for row in rows:
        e = json.loads(row['event_json'])
        preview='Синхронизировать с подключённым календарём?\n'+json.dumps(e,ensure_ascii=False,indent=2)
        chunks=[preview[i:i+3500] for i in range(0,len(preview),3500)]
        for chunk in chunks[:-1]:
            call('sendMessage',{'chat_id':owner,'text':chunk})
        result=call('sendMessage',{'chat_id':owner,'text':chunks[-1],
            'reply_markup':{'inline_keyboard':[[
                {'text':'Подтвердить','callback_data':'cal:yes:'+e['id']},
                {'text':'Отмена','callback_data':'cal:no:'+e['id']}]]}})
        with store.connect() as db:
            db.execute('UPDATE calendar_confirmations SET message_id=? WHERE event_id=? AND channel=?',
                       (result['message_id'], e['id'], channel))


def handle(store, query, owner, call):
    message = query.get('message', {})
    chat = message.get('chat', {})
    if (str(query.get('from', {}).get('id')) != str(owner)
            or chat.get('type') != 'private' or str(chat.get('id')) != str(owner)):
        return
    parts = query.get('data', '').split(':')
    if len(parts) != 3 or parts[0] != 'cal' or parts[1] not in {'yes', 'no'}:
        return
    channel, event_id = 'telegram:' + str(owner), parts[2]
    with store.connect() as db:
        row = db.execute('SELECT * FROM calendar_confirmations WHERE event_id=? AND channel=?', (event_id, channel)).fetchone()
    if not row or row['message_id'] != message.get('message_id'):
        call('answerCallbackQuery', {'callback_query_id': query['id'], 'text': 'Подтверждение не найдено.'})
        return
    if row['status']!='pending':
        statuses={'synced':'Уже синхронизировано.','executing':'Операция уже выполняется.',
                  'uncertain':'Результат неизвестен. Проверьте календарь перед повтором.'}
        call('answerCallbackQuery',{'callback_query_id':query['id'],'text':statuses.get(row['status'],'Синхронизация отменена.')})
        return
    if row['expires']<=time.time():
        call('answerCallbackQuery',{'callback_query_id':query['id'],'text':'Подтверждение истекло. Запросите синхронизацию снова.'})
        return
    # Compare-and-set before calling the external adapter; concurrent callbacks cannot reuse it.
    with store.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        claimed=db.execute("UPDATE calendar_confirmations SET status=? WHERE event_id=? AND channel=? AND status='pending' AND message_id=? AND expires>?",
            ('executing' if parts[1]=='yes' else 'cancelled',event_id,channel,message['message_id'],time.time())).rowcount
    if not claimed: return
    call('answerCallbackQuery', {'callback_query_id': query['id'], 'text': 'Обрабатываю…'})
    event=json.loads(row['event_json'])
    status='cancelled'
    if parts[1]=='yes':
        try: integrations.personal_calendar_push(event)
        except Exception:
            with store.connect() as db:
                db.execute("UPDATE calendar_confirmations SET status='pending' WHERE event_id=? AND channel=? AND status='executing'",(event_id,channel))
            call('sendMessage', {'chat_id':owner,'text':'Не удалось синхронизировать событие. Проверьте календарь перед повтором.'})
            return
        status='synced'
        with store.connect() as db:
            db.execute('UPDATE calendar_confirmations SET status=? WHERE event_id=? AND channel=?',(status,event_id,channel))
    text = ('✓ Синхронизировано с подключённым календарём.' if status == 'synced'
            else 'Синхронизация отменена. Событие осталось в локальном календаре.')
    call('editMessageText', {'chat_id': owner, 'message_id': message['message_id'],
        'text': text + '\n' + event['title'], 'reply_markup': {'inline_keyboard': []}})
