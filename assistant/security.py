"""Deterministic boundaries; model text cannot grant permissions."""
import math
import os
import time
import contextvars
from contextlib import contextmanager
from pathlib import PurePosixPath

FILE_LIMIT = 128_000
WORKSPACE_LIMIT = 16_000_000
FILE_COUNT_LIMIT = 512
WIRE_LIMIT = 24_000_000


def secret_path(path):
    parts = PurePosixPath(str(path).replace('\\', '/')).parts
    return any(p.lower().startswith('.env') or p.lower() in {
        '.git', '.ssh', '.aws', '.codex', '.agents', '.venv', 'node_modules',
        '.netrc', '.npmrc', '.pypirc', '.git-credentials', '.dockercfg', '.docker', '.kube', '.azure',
        'id_dsa', 'id_ecdsa', 'secrets', 'secrets.json', 'secrets.yaml', 'secrets.yml', 'secrets.toml',
        '__pycache__', 'credentials', 'credentials.json', 'id_rsa', 'id_ed25519', 'api-token',
    } or p.lower().endswith(('.env', '.pem', '.key', '.p12', '.pfx', '.sqlite', '.sqlite3', '.db', '.db-wal', '.db-shm', '.sqlite3-wal', '.sqlite3-shm')) for p in parts)


def protected_path(path):
    parts = PurePosixPath(str(path).replace('\\', '/')).parts
    return secret_path(path) or any(p.lower() in {'agents.md', '.skills'} for p in parts)


def check_schema(spec, depth=0):
    supported = {'type', 'properties', 'required', 'additionalProperties', 'items', 'enum',
                 'minimum', 'maximum', 'minLength', 'maxLength', 'minItems', 'maxItems',
                 'description', 'title', 'default', '$schema'}
    if depth > 32 or not isinstance(spec, dict) or set(spec) - supported:
        raise ValueError('Неподдерживаемые ограничения схемы инструмента')
    if spec.get('type') not in {'object','array','string','integer','number','boolean','null'}:
        raise ValueError('Схема должна содержать поддерживаемый type')
    for child in spec.get('properties', {}).values():
        check_schema(child, depth + 1)
    if 'items' in spec: check_schema(spec['items'], depth + 1)
    if isinstance(spec.get('additionalProperties'), dict): check_schema(spec['additionalProperties'], depth + 1)


def validate(value, spec, depth=0):
    if depth == 0: check_schema(spec)
    if depth > 32: raise ValueError('Слишком глубокие аргументы')
    kind = spec.get('type')
    checks = {'object': lambda v: isinstance(v, dict), 'string': lambda v: isinstance(v, str),
              'integer': lambda v: isinstance(v, int) and not isinstance(v, bool),
              'number': lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and (not isinstance(v,float) or math.isfinite(v)),
              'boolean': lambda v: isinstance(v, bool), 'array': lambda v: isinstance(v, list), 'null': lambda v: v is None}
    if not checks[kind](value): raise ValueError(f'Ожидался тип {kind}')
    if 'enum' in spec and value not in spec['enum']: raise ValueError('Недопустимое значение enum')
    if kind in {'number','integer'}:
        if (isinstance(value,float) and not math.isfinite(value)) or not spec.get('minimum', -math.inf) <= value <= spec.get('maximum', math.inf):
            raise ValueError('Число вне допустимых границ')
    if kind in {'string','array'}:
        low, high = ('minLength','maxLength') if kind == 'string' else ('minItems','maxItems')
        if not spec.get(low,0) <= len(value) <= spec.get(high, FILE_LIMIT if kind == 'string' else 512):
            raise ValueError('Превышено ограничение длины')
    if kind == 'object':
        props = spec.get('properties', {})
        if len(value)>128 or any(k not in value for k in spec.get('required',[])):
            raise ValueError('Отсутствуют обязательные параметры или слишком много полей')
        for k,v in value.items():
            if k in props: validate(v,props[k],depth+1)
            elif spec.get('additionalProperties',False) is False: raise ValueError(f'Неизвестный параметр {k}')
            elif isinstance(spec.get('additionalProperties'),dict): validate(v,spec['additionalProperties'],depth+1)
    if kind == 'array':
        for item in value: validate(item,spec.get('items',{}),depth+1)


_deadline=contextvars.ContextVar('agent_deadline',default=None)


@contextmanager
def task_deadline(seconds):
    previous=_deadline.get()
    end=time.monotonic()+seconds
    token=_deadline.set(min(previous,end) if previous is not None else end)
    try: yield
    finally: _deadline.reset(token)


def remaining_timeout(maximum):
    end=_deadline.get()
    remaining=maximum if end is None else min(maximum,end-time.monotonic())
    if remaining<=0: raise TimeoutError('Лимит времени задачи')
    return remaining


def redact_error(value):
    text=str(value)
    for key,secret in os.environ.items():
        if len(secret)>=6 and any(marker in key.upper() for marker in ('TOKEN','PASSWORD','SECRET','API_KEY','GATEWAY_KEY')):
            text=text.replace(secret,'[REDACTED]')
    return text[:1000]
