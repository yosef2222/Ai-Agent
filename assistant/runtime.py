"""One backend per state directory, including across different HTTP ports."""
import os
from contextlib import contextmanager


@contextmanager
def single_instance(state):
    state.mkdir(parents=True, exist_ok=True)
    with (state / 'backend.lock').open('a+b') as handle:
        handle.seek(0)
        if os.name == 'nt':
            import msvcrt
            if not handle.read(1):
                handle.write(b'0')
                handle.flush()
            handle.seek(0)
            acquire = lambda: msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            release = lambda: msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            acquire = lambda: fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            release = lambda: fcntl.flock(handle, fcntl.LOCK_UN)
        try:
            acquire()
        except OSError:
            raise RuntimeError('Backend уже использует эту папку state. Подключитесь через chat или остановите первый backend.') from None
        try:
            yield
        finally:
            handle.seek(0)
            release()


@contextmanager
def file_mutex(path):
    """Blocking cross-process mutex for budget check + request + charge."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a+b') as handle:
        if os.name == 'nt':
            import msvcrt
            import time
            handle.seek(0)
            if not handle.read(1):
                handle.write(b'0')
                handle.flush()
            handle.seek(0)
            while True:
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    time.sleep(.05)
            release = lambda: msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX)
            release = lambda: fcntl.flock(handle, fcntl.LOCK_UN)
        try:
            yield
        finally:
            handle.seek(0)
            release()
