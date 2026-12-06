"""Small terminal presentation layer; no third-party dependencies."""
import os
import shutil
import sys
import time


class ChatUI:
    def __init__(self):
        self.terminal = sys.stdout.isatty()
        self.color = self.terminal and 'NO_COLOR' not in os.environ and os.getenv('TERM') != 'dumb'
        self.width = min(shutil.get_terminal_size((80, 24)).columns, 72)
        self.started = 0

    def paint(self, text, code):
        return f'\033[{code}m{text}\033[0m' if self.color else text

    def header(self, session, url):
        logo = (
            ' █████╗ ██╗    ████████╗███████╗██╗   ██╗',
            '██╔══██╗██║    ╚══██╔══╝██╔════╝██║   ██║',
            '███████║██║       ██║   ███████╗██║   ██║',
            '██╔══██║██║       ██║   ╚════██║██║   ██║',
            '██║  ██║██║       ██║   ███████║╚██████╔╝',
            '╚═╝  ╚═╝╚═╝       ╚═╝   ╚══════╝ ╚═════╝ ',
        )
        print()
        if self.width >= 44:
            for line, shade in zip(logo, (39, 45, 51, 45, 39, 33)):
                print('  ' + self.paint(line, f'1;38;5;{shade}'))
        else:
            print('  ' + self.paint('AI TSU', '1;36'))
        print('\n  ' + self.paint('Твой персональный AI-ассистент', '1'))
        print('  ' + self.paint('─' * max(1, self.width - 4), '38;5;24'))
        print('  ' + self.paint('Чат      ', '2') + session)
        print('  ' + self.paint('Backend  ', '2') + url)
        print('  ' + self.paint('/help — команды · /exit — выход · Tab — дополнение', '2'))
        print()

    def prompt(self):
        return self.paint('  ❯ ', '1;38;5;45')

    def task(self, ident):
        self.started = time.monotonic()
        if not self.terminal:
            print('Задача: ' + ident)

    def waiting(self):
        if self.terminal:
            elapsed = time.monotonic() - self.started
            frames = ('⠋', '⠙', '⠹', '⠸', '⠼', '⠴', '⠦', '⠧', '⠇', '⠏')
            frame = frames[int(elapsed * 8) % len(frames)]
            label = f'  {frame} AI TSU работает · {elapsed:.0f} с'
            print('\r' + self.paint(label, '36'), end='', flush=True)

    def clear_waiting(self):
        if self.terminal:
            print('\r' + ' ' * max(1, self.width - 1) + '\r', end='', flush=True)

    def result(self, text, failed=False):
        self.clear_waiting()
        if self.terminal:
            title = 'Ошибка задачи' if failed else 'AI TSU'
            print('  ' + self.paint(title, '1;31' if failed else '1;38;5;39'))
            print()
        print(text)
        if self.terminal:
            print()

    def error(self, text):
        self.clear_waiting()
        print(self.paint('  Ошибка: ', '1;31') + text, file=sys.stderr)

    def goodbye(self):
        self.clear_waiting()
        print('\n  ' + self.paint('До встречи в AI TSU.', '36') + '\n')
