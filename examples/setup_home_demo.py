"""Initialize only the new local HA demo container. Never touch an existing HA user."""
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import urllib.parse
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from assistant.config import Config
from assistant.setup_api import save_env


def main():
    Config.load()
    base = 'http://127.0.0.1:8123'
    client_id = base + '/'
    def request(path, data=None, token=None, form=False):
        headers = {'Content-Type': 'application/x-www-form-urlencoded' if form else 'application/json'}
        if token:
            headers['Authorization'] = 'Bearer ' + token
        body = (urllib.parse.urlencode(data).encode() if form else json.dumps(data).encode()) if data is not None else None
        with urllib.request.urlopen(urllib.request.Request(base + path, body, headers), timeout=40) as response:
            return json.load(response)
    status = request('/api/onboarding')
    if any(s['step'] == 'user' and s['done'] for s in status):
        raise SystemExit('Пользователь HA уже существует. Новая учётная запись не создавалась. Используйте существующий токен или профиль HA.')
    password = secrets.token_urlsafe(24)
    save_env({'HOME_DEMO_USERNAME': 'lab_owner', 'HOME_DEMO_PASSWORD': password})
    result = request('/api/onboarding/users', {'client_id': client_id, 'name': 'Lab Owner',
        'username': 'lab_owner', 'password': password, 'language': 'en'})
    tokens = request('/auth/token', {'grant_type': 'authorization_code', 'code': result['auth_code'], 'client_id': client_id}, form=True)
    access = tokens['access_token']
    created = subprocess.run(['node', str(Path(__file__).with_name('home_token.mjs'))],
        input=json.dumps({'base': base, 'access_token': access}), text=True, capture_output=True, timeout=25)
    if created.returncode or not created.stdout.strip():
        raise SystemExit('Не удалось создать токен HA. Пароль стенда сохранён локально; создайте Long-lived access token в профиле HA.')
    save_env({'HOME_ASSISTANT_URL': base, 'HOME_ASSISTANT_TOKEN': created.stdout.strip(),
              'HOME_ASSISTANT_DEMO': '1'})
    for path in ('/api/onboarding/core_config', '/api/onboarding/analytics'):
        request(path, {}, access)
    request('/api/onboarding/integration', {'client_id': client_id, 'redirect_uri': client_id + '?auth_callback=1'}, access)
    print('Home Assistant demo настроен. Виртуальные лампы: http://127.0.0.1:8123. Токен и пароль сохранены только в .env.')


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        raise SystemExit('Ошибка настройки HA: ' + type(exc).__name__ + '. Проверьте запуск контейнера.') from None
