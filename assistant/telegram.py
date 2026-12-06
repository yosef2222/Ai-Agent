"""Telegram transport and local owner pairing, without a Telegram SDK."""
from .http_security import safe_open, read_json
import getpass
import json
import re
import secrets
import time
import urllib.error
import urllib.request
from .setup_api import save_env


def request(token, method, data=None, timeout=15):
    if not re.fullmatch(r'[A-Za-z][A-Za-z0-9]*', method):
        raise ValueError('Некорректный метод Telegram')
    req = urllib.request.Request('https://api.telegram.org/bot' + token + '/' + method,
        json.dumps(data or {}).encode(), {'Content-Type': 'application/json'})
    try:
        with safe_open(req, timeout=timeout) as response:
            result = read_json(response)
    except urllib.error.HTTPError as error:
        # Telegram embeds the bot credential in the URL: never expose the URL/exception.
        raise RuntimeError('Telegram API: HTTP ' + str(error.code) + '. Проверьте токен и отсутствие другого polling-клиента.') from None
    except Exception:
        raise RuntimeError('Не удалось подключиться к Telegram API. Проверьте сеть.') from None
    if not result.get('ok'):
        raise RuntimeError('Telegram API отклонил запрос')
    return result['result']


def owner_message(update, owner):
    message = update.get('message', {})
    sender, chat = message.get('from', {}), message.get('chat', {})
    if sender.get('is_bot') or str(sender.get('id')) != str(owner) or chat.get('type') != 'private':
        return None
    if str(chat.get('id')) != str(owner) or not isinstance(message.get('text'), str):
        return None
    return message


def configure(config):
    print('Подключение вашего Telegram-бота. Токен будет введён скрыто и сохранён локально.')
    token = getpass.getpass('Токен от BotFather: ').strip()
    if not re.fullmatch(r'\d+:[A-Za-z0-9_-]+', token):
        raise ValueError('Неверный формат токена. Скопируйте токен из BotFather целиком.')
    me = request(token, 'getMe')
    username = me.get('username') or next(iter(me.get('active_usernames', [])), '')
    if not re.fullmatch(r'[A-Za-z0-9_]+', username):
        raise RuntimeError('Telegram не вернул имя бота')
    webhook = request(token, 'getWebhookInfo')
    if webhook.get('url'):
        raise RuntimeError('У бота настроен webhook. Сначала отключите прежнее подключение; настройка ничего не изменила.')
    challenge = secrets.token_urlsafe(18)
    print('\nОткройте следующую ссылку в Telegram и нажмите START:')
    print('https://t.me/' + username + '?start=' + challenge)
    print('Ожидаю ваш /start с кодом привязки (до 3 минут). Произвольный первый собеседник владельцем не назначается.')
    offset = 0
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        updates = request(token, 'getUpdates', {'offset': offset, 'timeout': 5, 'allowed_updates': ['message']})
        matched = None
        for update in updates:
            offset = max(offset, update['update_id'] + 1)
            message = update.get('message', {})
            sender, chat = message.get('from', {}), message.get('chat', {})
            if (message.get('text') == '/start ' + challenge and chat.get('type') == 'private'
                    and not sender.get('is_bot') and sender.get('id') == chat.get('id') and sender.get('id')):
                matched = sender['id']
        if matched:
            save_env({'TELEGRAM_BOT_TOKEN': token, 'TELEGRAM_OWNER_ID': str(matched), 'TELEGRAM_BOT_USERNAME': username})
            config.state.mkdir(parents=True, exist_ok=True)
            (config.state/'telegram-offset').write_text(str(offset))
            print('\nБот @' + username + ' привязан к вашему личному чату.')
            print('Токен и ID сохранены в .env с правами 0600. Перезапустите backend, затем напишите боту сообщение.')
            return
    raise RuntimeError('Время ожидания истекло. Запустите configure-telegram ещё раз и откройте новую ссылку. Настройки не изменены.')
