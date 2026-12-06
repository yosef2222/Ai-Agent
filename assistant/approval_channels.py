"""Owner UI adapters. Never registered as tools available to a model."""
import json


def deliver_telegram(agent, owner, call):
    channel='telegram:'+str(owner)
    for row in agent.tools.approvals.pending():
        if row['channel']!=channel or row['message_id'] is not None: continue
        text='Разрешить действие?\n'+row['tool']+'\n'+json.dumps(row['arguments'],ensure_ascii=False)
        if row['payload'] is not None: text+='\nДанные: '+json.dumps(row['payload'],ensure_ascii=False)
        # Never approve an action whose full parameters could not be reviewed.
        if len(text)>3500:
            text='Большая операция '+row['tool']+'. Просмотрите полные параметры и подтвердите в веб-интерфейсе или CLI.'
            keyboard=[]
        else:
            keyboard=[[{'text':'Подтвердить','callback_data':'act:yes:'+row['id']},
                       {'text':'Отмена','callback_data':'act:no:'+row['id']}]]
        result=call('sendMessage',{'chat_id':owner,'text':text,'reply_markup':{'inline_keyboard':keyboard}})
        with agent.store.connect() as db:
            db.execute("UPDATE action_approvals SET message_id=? WHERE id=? AND status='pending'",(result['message_id'],row['id']))


def handle_telegram(agent, query, owner, call):
    message=query.get('message',{});chat=message.get('chat',{})
    if str(query.get('from',{}).get('id'))!=str(owner) or chat.get('type')!='private' or str(chat.get('id'))!=str(owner): return
    parts=query.get('data','').split(':')
    if len(parts)!=3 or parts[0]!='act' or parts[1] not in {'yes','no'}: return
    with agent.store.connect() as db:
        row=db.execute('SELECT session FROM action_approvals WHERE id=?',(parts[2],)).fetchone()
    if not row: return
    try:
        result=agent.resolve_approval(parts[2],row['session'],parts[1]=='yes','telegram:'+str(owner),message.get('message_id'))
        text=json.dumps(result,ensure_ascii=False)[:3500]
    except ValueError:
        text='Подтверждение отсутствует, истекло или уже использовано.'
    call('answerCallbackQuery',{'callback_query_id':query['id'],'text':'Обработано'})
    call('editMessageText',{'chat_id':owner,'message_id':message['message_id'],'text':text,'reply_markup':{'inline_keyboard':[]}})
