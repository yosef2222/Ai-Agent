"""Reproducible free local services; infrastructure, not an agent framework."""
import secrets
import shutil
import urllib.error
from pathlib import Path
from .config import Config
from .setup_api import save_env
from .integrations import caldav_request


def prepare():
    if not Path('.env').exists():
        shutil.copyfile('.env.example', '.env')
        Path('.env').chmod(0o600)
    config = Config.load()
    import os
    defaults = {'SEARXNG_URL': 'http://127.0.0.1:8088',
        'MODEL_DB_PASSWORD': secrets.token_hex(32), 'LITELLM_SALT_KEY': secrets.token_hex(32),
        'SEARXNG_SECRET': secrets.token_urlsafe(32), 'CALDAV_USERNAME': 'owner',
        'CALDAV_PASSWORD': secrets.token_urlsafe(32),
        'CALDAV_CALENDAR_URL': 'http://127.0.0.1:5232/owner/personal/',
        'EXTERNAL_CALENDAR_URL': 'https://f1.vidmar.net/calendar.ics',
        'GITHUB_REPOSITORY': 'python/cpython'}
    if not os.getenv('LLM_GATEWAY_KEY') or os.getenv('LLM_GATEWAY_KEY') == 'sk-local-change-me':
        defaults['LLM_GATEWAY_KEY'] = 'sk-' + secrets.token_urlsafe(32)
    save_env({k: v for k, v in defaults.items() if not os.getenv(k) or k == 'LLM_GATEWAY_KEY'})
    config.state.mkdir(parents=True, exist_ok=True)
    config.root.mkdir(parents=True, exist_ok=True)
    if not (config.root/'mcp_server.py').exists():
        shutil.copyfile('examples/mcp_server.py', config.root/'mcp_server.py')
    if not (config.state/'mcp.json').exists():
        shutil.copyfile('examples/mcp.json', config.state/'mcp.json')
    print('Local search, calendar and MCP settings prepared. Existing values preserved; secrets hidden.')


def init_calendar():
    Config.load()
    body = b'''<?xml version="1.0" encoding="utf-8"?>
    <c:mkcalendar xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><d:set><d:prop>
    <d:displayname>Personal calendar</d:displayname>
    <c:supported-calendar-component-set><c:comp name="VEVENT"/></c:supported-calendar-component-set>
    </d:prop></d:set></c:mkcalendar>'''
    try:
        caldav_request('MKCALENDAR', body=body)
        print('Personal CalDAV calendar created.')
    except urllib.error.HTTPError as error:
        if error.code == 405:
            # Prove this is an existing calendar, not a missing unsupported endpoint.
            from .integrations import personal_calendar_read
            personal_calendar_read()
            print('Personal CalDAV calendar already exists.')
        else:
            raise RuntimeError('CalDAV initialization failed: HTTP ' + str(error.code)) from None
