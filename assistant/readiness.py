"""Readiness evidence. Configuration is never presented as a successful live test."""
import datetime as dt
import json
import os
from . import integrations
from .gateway import Gateway
from .store import Store
from .telemetry import Telemetry


def check(config, live=False):
    checks = []
    def add(name, configured, probe=None):
        status = 'configured' if configured else 'missing'
        detail = ''
        if configured and live and probe:
            try:
                result = probe()
                if result is False:
                    raise RuntimeError('Empty result')
                status = 'verified'
            except Exception as exc:
                status, detail = 'failed', type(exc).__name__
        checks.append({'name': name, 'status': status, 'error_type': detail})

    def llm():
        gateway = Gateway(config, Store(config.state/'agent.sqlite3'), Telemetry(config.state, config.otlp))
        answer = gateway.complete([{'role': 'user', 'content': 'Ответь одним словом: готово'}], purpose='readiness', max_tokens=32)
        if not answer.get('content'):
            raise RuntimeError('Empty LLM response')
    add('llm_gateway', not config.demo and bool(config.gateway_url), llm)
    add('web_search', bool(os.getenv('BRAVE_SEARCH_API_KEY') or os.getenv('SEARXNG_URL')),
        lambda: bool(integrations.search_web('Python official documentation')))
    add('personal_calendar', bool(os.getenv('CALDAV_CALENDAR_URL')), integrations.personal_calendar_read)
    add('external_calendar', bool(os.getenv('EXTERNAL_CALENDAR_URL')), integrations.read_external_calendar)
    add('github', True, lambda: integrations.github(os.getenv('GITHUB_REPOSITORY', 'python/cpython'), 'repo'))
    add('mcp', bool(config.mcp_servers()))
    add('otlp', bool(config.otlp))
    add('telegram_optional', bool(os.getenv('TELEGRAM_BOT_TOKEN') and os.getenv('TELEGRAM_OWNER_ID')))
    required = {'llm_gateway', 'web_search', 'personal_calendar', 'external_calendar', 'github'}
    return {'checked_at': dt.datetime.now(dt.timezone.utc).isoformat(), 'live': live,
        'required_connections_verified': all(c['status']=='verified' for c in checks if c['name'] in required),
        'scope': 'Проверяет подключения. Полные проверки ядра, MCP и sandbox выполняются отдельными тестами.',
        'checks': checks}
