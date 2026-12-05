import argparse
import json
import os
import time
import urllib.error
import urllib.request
from .config import Config
from .core import Agent


def main():
    parser = argparse.ArgumentParser(description='Персональный AI-ассистент — лабораторная №1')
    parser.add_argument('--demo', action='store_true', help='Детерминированная демонстрация без LLM')
    sub = parser.add_subparsers(dest='command', required=True)
    srv = sub.add_parser('serve', help='Общий backend, очередь, веб-чат, планировщик, Telegram')
    srv.add_argument('--host', default='127.0.0.1')
    srv.add_argument('--port', type=int, default=8765)
    chat = sub.add_parser('chat', help='CLI-клиент общей очереди запущенного backend')
    chat.add_argument('prompt', nargs='?')
    chat.add_argument('--url', default='http://127.0.0.1:8765')
    chat.add_argument('--session',default='default',help='ID чата; default — общий чат с Telegram')
    sub.add_parser('check', help='Проверить настройки без внешних запросов')
    api_setup = sub.add_parser('configure-api', help='Безопасно ввести API-ключ в локальном терминале')
    api_setup.add_argument('--provider', choices=['custom', 'deepseek'], default='custom')
    sub.add_parser('configure-telegram', help='Скрытый ввод токена и привязка владельца по одноразовой ссылке')
    sub.add_parser('prepare-local', help='Подготовить бесплатный поиск, личный календарь и MCP')
    sub.add_parser('init-calendar', help='Создать коллекцию личного CalDAV-календаря')
    doctor = sub.add_parser('doctor', help='Отчёт о готовности интеграций без раскрытия ключей')
    doctor.add_argument('--live', action='store_true', help='Проверить реальные внешние соединения и LLM (возможна тарификация провайдера)')
    args = parser.parse_args()
    config = Config.load(args.demo)
    if args.command == 'configure-telegram':
        from .telegram import configure
        try:
            configure(config)
        except (ValueError, RuntimeError) as exc:
            raise SystemExit(str(exc)) from None
    elif args.command == 'prepare-local':
        from .local_services import prepare
        prepare()
    elif args.command == 'init-calendar':
        from .local_services import init_calendar
        init_calendar()
    elif args.command == 'configure-api':
        from .setup_api import configure
        configure(args.provider)
    elif args.command == 'serve':
        from .server import serve
        from .runtime import single_instance
        with single_instance(config.state):
            serve(Agent(config), args.host, args.port)
    elif args.command == 'doctor':
        from .readiness import check
        report = check(config, live=args.live)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        if not report['required_connections_verified']:
            raise SystemExit(1)
    elif args.command == 'check':
        import shutil
        print(json.dumps({'workspace': str(config.root), 'demo': config.demo, 'gateway': config.gateway_url,
            'gateway_key_configured': bool(config.gateway_key), 'docker_installed': bool(shutil.which('docker')),
            'brave_configured': bool(os.getenv('BRAVE_SEARCH_API_KEY')), 'timezone': config.timezone}, ensure_ascii=False, indent=2))
    else:
        from .cli_ui import ChatUI
        ui = ChatUI()
        def request(path, data=None):
            req = urllib.request.Request(args.url.rstrip('/') + path,
                json.dumps(data).encode() if data is not None else None,
                {'Content-Type': 'application/json', 'Authorization': 'Bearer ' + config.api_token})
            with urllib.request.urlopen(req, timeout=15) as result:
                return json.load(result)
        def send(prompt):
            ident = request('/api/tasks', {'prompt': prompt,'session':args.session})['id']
            ui.task(ident)
            while True:
                ui.waiting()
                result = request('/api/tasks/' + ident)
                if result['status'] in {'done', 'failed'}:
                    ui.result(result['result'], failed=result['status'] == 'failed')
                    return
                time.sleep(.3)
        if args.prompt:
            send(args.prompt)
        else:
            ui.header(args.session, args.url)
            try:
                while True:
                    prompt = input(ui.prompt())
                    if prompt.strip() == '/exit':
                        break
                    if prompt.strip():
                        try:
                            send(prompt)
                        except (OSError, ValueError) as exc:
                            if isinstance(exc, urllib.error.HTTPError):
                                ui.error(f'Backend вернул HTTP {exc.code}. Проверь доступ и токен.')
                            elif isinstance(exc, OSError):
                                ui.error('Нет связи с backend. Запусти python3 -m assistant serve и проверь --url.')
                            else:
                                ui.error('Backend вернул некорректный ответ.')
            except (EOFError, KeyboardInterrupt):
                pass
            finally:
                ui.goodbye()


if __name__ == '__main__':
    main()
