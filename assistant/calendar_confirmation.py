"""Durable, owner-only Telegram approval of an exact CalDAV event snapshot."""
import json
from . import integrations


def prepare(store, event_id, channel):
    with store.connect() as db:
        event = db.execute('SELECT * FROM calendar WHERE id=?', (event_id,)).fetchone()
        if not event:
            raise ValueError('Событие не найдено')
        db.execute('INSERT OR IGNORE INTO calendar_confirmations(event_id,channel,event_json) VALUES (?,?,?)',
                   (event_id, channel, json.dumps(dict(event), ensure_ascii=False)))


def deliver(store, owner, call):
    channel = 'telegram:' + str(owner)
    with store.connect() as db:
        rows = db.execute("SELECT * FROM calendar_confirmations WHERE channel=? AND status='pending' AND message_id IS NULL", (channel,)).fetchall()
    for row in rows:
        e = json.loads(row['event_json'])
        result = call('sendMessage', {'chat_id': owner,
            'text': 'Синхронизировать с подключённым календарём?\n' + e['title'] + '\n' + e['start'] + ' — ' + e['end'],
            'reply_markup': {'inline_keyboard': [[
                {'text': 'Подтвердить', 'callback_data': 'cal:yes:' + e['id']},
                {'text': 'Отмена', 'callback_data': 'cal:no:' + e['id']}]]}})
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
    if row['status'] != 'pending':
        call('answerCallbackQuery', {'callback_query_id': query['id'], 'text':
            'Уже синхронизировано.' if row['status'] == 'synced' else 'Синхронизация отменена.'})
        return
    call('answerCallbackQuery', {'callback_query_id': query['id'], 'text': 'Обрабатываю…'})
    event = json.loads(row['event_json'])
    status = row['status']
    if status == 'pending':
        if parts[1] == 'yes':
            try:
                integrations.personal_calendar_push(event)
            except Exception:
                call('sendMessage', {'chat_id': owner, 'text': 'Не удалось синхронизировать событие. Проверьте подключение календаря и нажмите кнопку ещё раз.'})
                return
            status = 'synced'
        else:
            status = 'cancelled'
        with store.connect() as db:
            db.execute('UPDATE calendar_confirmations SET status=? WHERE event_id=? AND channel=?', (status, event_id, channel))
    text = ('✓ Синхронизировано с подключённым календарём.' if status == 'synced'
            else 'Синхронизация отменена. Событие осталось в локальном календаре.')
    call('editMessageText', {'chat_id': owner, 'message_id': message['message_id'],
        'text': text + '\n' + event['title'], 'reply_markup': {'inline_keyboard': []}})
