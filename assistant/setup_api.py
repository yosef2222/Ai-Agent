"""Local terminal setup. API keys are never echoed or passed as CLI arguments."""
import getpass
import math
import os
import tempfile
from pathlib import Path


def save_env(updates, path=Path('.env')):
    lines = path.read_text().splitlines() if path.exists() else Path('.env.example').read_text().splitlines()
    remaining = dict(updates)
    for i, line in enumerate(lines):
        if '=' in line and not line.lstrip().startswith('#'):
            name = line.split('=', 1)[0].strip()
            if name in remaining:
                lines[i] = name + '=' + remaining.pop(name)
    lines.extend(k + '=' + v for k, v in remaining.items())
    fd, temporary = tempfile.mkstemp(prefix='.env-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as stream:
            stream.write('\n'.join(lines) + '\n')
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def configure(provider='custom'):
    print('Параметры upstream API. Модель по-прежнему вызывается только через локальный LiteLLM.')
    if provider == 'deepseek':
        model, base = 'deepseek/deepseek-flash', 'https://api.deepseek.com'
        incoming, outgoing, budget = 0.3, 1.2, 2.0
        print('DeepSeek Flash через LiteLLM. Верхние тарифы USD/1M: 0.30 вход, 1.20 выход. Лимит проекта: $2.')
    else:
        model = input('Модель для LiteLLM (например openai/<model-id>): ').strip()
        base = input('OpenAI-совместимый base URL: ').strip().rstrip('/')
        incoming = float(input('Цена 1 млн входных токенов в USD (верхняя оценка): '))
        outgoing = float(input('Цена 1 млн выходных токенов в USD (верхняя оценка): '))
        budget = float(input('Общий лимит расходов проекта в USD: '))
    if not model or not base.startswith('https://'):
        raise ValueError('Укажите модель и HTTPS base URL из официальной документации провайдера')
    if not all(math.isfinite(x) and x > 0 for x in (incoming, outgoing, budget)):
        raise ValueError('Для платного API тарифы и бюджет должны быть положительными')
    key = getpass.getpass('Секретный API-ключ (ввод скрыт): ').strip()
    if not key or any(c in key for c in '\r\n'):
        raise ValueError('Некорректный ключ')
    save_env({'UPSTREAM_MODEL': model, 'UPSTREAM_API_BASE': base, 'UPSTREAM_API_KEY': key,
        'LLM_INPUT_USD_PER_MILLION': str(incoming), 'LLM_OUTPUT_USD_PER_MILLION': str(outgoing),
        'LLM_BUDGET_USD': str(budget), 'AGENT_STATE': 'state-live',
        'LLM_PROXY_CONFIG': './litellm.deepseek.yaml' if provider == 'deepseek' else './litellm.yaml'})
    print('Сохранено в .env с правами 0600. Значение ключа не выводится. Пересоздайте gateway и перезапустите backend.')
