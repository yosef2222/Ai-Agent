"""Cheaper model views; full protocol messages remain in the conversation store."""
import copy
import json


def dumps(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def model_messages(messages):
    """Shorten old large tool outputs, never the active user turn or call IDs."""
    current = max((i for i, m in enumerate(messages) if m['role'] == 'user'), default=0)
    result = []
    for i, message in enumerate(messages):
        item = message
        content = message.get('content')
        if i < current and message['role'] == 'tool' and isinstance(content, str) and len(content.encode()) > 1600:
            try:
                original = json.loads(content)
            except ValueError:
                original = {}
            # Keep failures intact: the next turn may be explicitly trying to fix them.
            if not isinstance(original, dict) or original.get('ok') is not False:
                item = dict(message)
                item['content'] = dumps({'ok': original.get('ok') if isinstance(original, dict) else None,
                    'historical_result_shortened': True,
                    'original_call_id': message.get('tool_call_id'),
                    'preview': content.encode()[:900].decode('utf-8', errors='ignore'),
                    'note': 'Фрагмент старого результата. Полные данные: history_tool_result с этим tool_call_id. Не повторяй изменения.'})
        result.append(item)
    return result


def model_tool_result(name, result):
    """Lossless tabular representation for repetitive offer records."""
    if name != 'products_search' or not result.get('ok') or not isinstance(result.get('result'), dict):
        return result
    body = result['result']
    offers = body.get('offers')
    if not offers or not all(isinstance(row, dict) for row in offers):
        return result
    projected = copy.deepcopy(result)
    columns = list(dict.fromkeys(key for row in offers for key in row))
    projected['result']['offer_columns'] = columns
    projected['result']['offers'] = [[row.get(key) for key in columns] for row in offers]
    projected['result']['offers_format'] = 'Каждая строка offers соответствует offer_columns в том же порядке.'
    return projected
