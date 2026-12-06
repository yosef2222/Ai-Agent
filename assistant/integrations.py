import datetime as dt
import json
import os
import re
import urllib.parse
import urllib.request
import uuid
from zoneinfo import ZoneInfo
from .http_security import safe_open, read_body


def fetch(url, headers=None, data=None):
    if urllib.parse.urlparse(url).scheme not in {"http", "https"}:
        raise ValueError("Только HTTP(S)")
    req = urllib.request.Request(url, data=data, headers=headers or {})
    with safe_open(req, timeout=20) as response:
        body = read_body(response)
        if len(body) > 2_000_000:
            raise ValueError("Ответ превышает 2 MB")
        return body.decode("utf-8")


def search_web(query, count=5):
    key = os.getenv("BRAVE_SEARCH_API_KEY")
    count = min(max(int(count), 1), 10)
    if not key and os.getenv('SEARXNG_URL'):
        url = os.environ['SEARXNG_URL'].rstrip('/') + '/search?' + urllib.parse.urlencode({'q': query, 'format': 'json', 'safesearch': 2})
        result = json.loads(fetch(url, {'Accept': 'application/json'}))
        rows = [{'title': r.get('title', ''), 'url': r['url'], 'snippet': r.get('content', '')}
                for r in result.get('results', []) if urllib.parse.urlparse(r.get('url', '')).scheme in {'https', 'http'}
                and urllib.parse.urlparse(r.get('url', '')).hostname]
        if not rows:
            raise RuntimeError('Поиск не вернул результатов. Проверьте поисковые движки SearXNG или повторите запрос позже.')
        return rows[:count]
    if not key:
        raise RuntimeError("Настройте SEARXNG_URL или BRAVE_SEARCH_API_KEY в .env для веб-поиска")
    url = "https://api.search.brave.com/res/v1/web/search?" + urllib.parse.urlencode({"q": query, "count": min(max(int(count), 1), 10)})
    result = json.loads(fetch(url, {"X-Subscription-Token": key, "Accept": "application/json"}))
    return [{"title": r['title'], "url": r['url'], "snippet": r.get('description', '')} for r in result.get('web', {}).get('results', [])]


def github(repository, kind="issues"):
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*/[A-Za-z0-9_][A-Za-z0-9_.-]*", repository):
        raise ValueError("repository: owner/repo")
    if kind not in {"issues", "pulls", "commits", "repo"}:
        raise ValueError("kind: issues, pulls, commits, repo")
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "personal-agent-lab", "X-GitHub-Api-Version": "2022-11-28"}
    if os.getenv("GITHUB_TOKEN"):
        headers['Authorization'] = "Bearer " + os.environ['GITHUB_TOKEN']
    path = "" if kind == "repo" else "/" + kind + "?per_page=10"
    result = json.loads(fetch("https://api.github.com/repos/" + repository + path, headers))
    if isinstance(result, dict):
        return {k: result.get(k) for k in ('full_name', 'description', 'html_url', 'open_issues_count', 'stargazers_count')}
    return [{k: r.get(k) for k in ('number', 'title', 'state', 'html_url', 'sha', 'commit')} for r in result]


def parse_date(value, timezone="Asia/Tomsk"):
    result = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    return result if result.tzinfo else result.replace(tzinfo=ZoneInfo(timezone))


def ics_escape(text):
    text=text.replace('\r\n','\n').replace('\r','\n')
    return text.replace('\\', '\\\\').replace('\n', '\\n').replace(';', '\\;').replace(',', '\\,')


def calendar_ics(events):
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Personal Agent Lab//RU"]
    for e in events:
        stamp = lambda key: parse_date(e[key]).astimezone(dt.timezone.utc).strftime('%Y%m%dT%H%M%SZ')
        lines += ["BEGIN:VEVENT", "UID:"+e['id']+"@personal-agent", "DTSTAMP:"+dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%SZ'),
                  "DTSTART:"+stamp('start'), "DTEND:"+stamp('end'), "SUMMARY:"+ics_escape(e['title']),
                  "DESCRIPTION:"+ics_escape(e['description']), "END:VEVENT"]
    lines += ["END:VCALENDAR"]
    # Fold by UTF-8 bytes, preserving character boundaries.
    folded = []
    for line in lines:
        part = ""
        for char in line:
            if len((part + char).encode()) > 73:
                folded.append(part)
                part = " "
            part += char
        folded.append(part)
    return '\r\n'.join(folded) + '\r\n'


def parse_ics(text):
    text = re.sub(r"\r?\n[ \t]", "", text)
    events, current = [], None
    for line in text.splitlines():
        if line == "BEGIN:VEVENT":
            current = {}
        elif line == "END:VEVENT":
            if current is not None:
                events.append(current)
            current = None
        elif current is not None and ':' in line:
            key, value = line.split(':', 1)
            field = key.split(';')[0]
            if field in {"UID", "SUMMARY", "DTSTART", "DTEND", "LOCATION", "RRULE", "EXDATE", "RECURRENCE-ID"}:
                current[key] = value.replace('\\n', '\n').replace('\\,', ',').replace('\\;', ';').replace('\\\\', '\\')
    return events[:200]


def read_external_calendar():
    url = os.getenv("EXTERNAL_CALENDAR_URL")
    if not url:
        raise RuntimeError("Укажите EXTERNAL_CALENDAR_URL (ICS-ссылка расписания)")
    text = fetch(url)
    if 'BEGIN:VCALENDAR' not in text:
        raise ValueError('Внешний источник вернул не ICS-календарь')
    return {"events": parse_ics(text), "note": "RRULE и TZID сохранены; повторяющиеся события не разворачиваются."}


def product_search(query, max_price=None, currency=None, in_stock_only=False, urls=None):
    from .products import search_products
    return search_products(query, max_price, currency, in_stock_only, urls)


def home_assistant(domain, service, entity_id):
    base, token = os.getenv('HOME_ASSISTANT_URL'), os.getenv('HOME_ASSISTANT_TOKEN')
    if not base or not token:
        raise RuntimeError("Укажите HOME_ASSISTANT_URL и HOME_ASSISTANT_TOKEN")
    if domain not in {'light', 'switch'} or service not in {'turn_on', 'turn_off'} or not re.fullmatch(re.escape(domain) + r'\.[a-z0-9_]+', entity_id):
        raise ValueError("Разрешено только включение/выключение light и switch")
    headers = {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'}
    before = json.loads(fetch(base.rstrip('/') + '/api/states/' + entity_id, headers))
    if before.get('state') in {'unavailable', 'unknown'}:
        raise RuntimeError('Устройство недоступно; команда не отправлена')
    fetch(base.rstrip('/') + '/api/services/' + domain + '/' + service,
          headers, json.dumps({'entity_id': entity_id}).encode())
    after = json.loads(fetch(base.rstrip('/') + '/api/states/' + entity_id, headers))
    expected = 'on' if service == 'turn_on' else 'off'
    return {'entity_id': entity_id, 'before': before.get('state'), 'after': after.get('state'),
            'confirmed': after.get('state') == expected, 'demo': os.getenv('HOME_ASSISTANT_DEMO') == '1',
            'note': 'Виртуальное устройство демонстрационного стенда; физической лампы нет.' if os.getenv('HOME_ASSISTANT_DEMO') == '1' else 'Состояние прочитано из Home Assistant после команды.'}


def home_devices():
    base, token = os.getenv('HOME_ASSISTANT_URL'), os.getenv('HOME_ASSISTANT_TOKEN')
    if not base or not token:
        raise RuntimeError('Home Assistant не настроен')
    states = json.loads(fetch(base.rstrip('/') + '/api/states', {'Authorization': 'Bearer ' + token}))
    return {'demo': os.getenv('HOME_ASSISTANT_DEMO') == '1', 'devices': [
        {'entity_id': s['entity_id'], 'name': s.get('attributes', {}).get('friendly_name', s['entity_id']), 'state': s['state']}
        for s in states if s.get('entity_id', '').split('.')[0] in {'light', 'switch'}][:100]}


def caldav_request(method, suffix='', body=None):
    import base64
    base = os.getenv('CALDAV_CALENDAR_URL', '')
    if not base:
        raise RuntimeError('Укажите CALDAV_CALENDAR_URL — URL коллекции личного календаря')
    if not base.startswith('https://') and not base.startswith('http://127.0.0.1:'):
        raise ValueError('CalDAV требует HTTPS (кроме localhost)')
    credentials = os.getenv('CALDAV_USERNAME', '') + ':' + os.getenv('CALDAV_PASSWORD', '')
    headers = {'Authorization': 'Basic ' + base64.b64encode(credentials.encode()).decode(), 'Depth': '1',
        'Content-Type': 'text/calendar; charset=utf-8' if method == 'PUT' else 'application/xml; charset=utf-8'}
    if method == 'PUT':
        headers['If-None-Match'] = '*'
    req = urllib.request.Request(base.rstrip('/') + '/' + suffix, data=body, headers=headers, method=method)
    with safe_open(req, timeout=20) as response:
        result = read_body(response)
        if len(result) > 2_000_000:
            raise ValueError('Ответ CalDAV превышает 2 MB')
        return result.decode()


def personal_calendar_read():
    import xml.etree.ElementTree as ET
    body = b'''<?xml version="1.0" encoding="utf-8"?>
    <c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">
      <d:prop><d:getetag/><c:calendar-data/></d:prop>
      <c:filter><c:comp-filter name="VCALENDAR"><c:comp-filter name="VEVENT"/></c:comp-filter></c:filter>
    </c:calendar-query>'''
    root = ET.fromstring(caldav_request('REPORT', body=body))
    events = []
    for element in root.findall('.//{urn:ietf:params:xml:ns:caldav}calendar-data'):
        events.extend(parse_ics(element.text or ''))
    return events[:200]


def personal_calendar_push(event):
    caldav_request('PUT', event['id'] + '.ics', calendar_ics([event]).encode())
    return {'uploaded': True, 'id': event['id']}
