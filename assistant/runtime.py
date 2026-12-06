"""One backend per state directory, including across different HTTP ports."""
import os
import errno
import time
from .security import remaining_timeout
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
def file_mutex(path,timeout=180):
    """Cross-process budget mutex with a bounded wait, including the task deadline."""
    deadline=time.monotonic()+remaining_timeout(timeout)
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.open('a+b') as handle:
        if os.name=='nt':
            import msvcrt
            handle.seek(0)
            if not handle.read(1):handle.write(b'0');handle.flush()
            handle.seek(0)
            acquire=lambda:msvcrt.locking(handle.fileno(),msvcrt.LK_NBLCK,1)
            release=lambda:msvcrt.locking(handle.fileno(),msvcrt.LK_UNLCK,1)
        else:
            import fcntl
            acquire=lambda:fcntl.flock(handle,fcntl.LOCK_EX|fcntl.LOCK_NB)
            release=lambda:fcntl.flock(handle,fcntl.LOCK_UN)
        while True:
            left=deadline-time.monotonic()
            if left<=0:raise TimeoutError('Лимит ожидания блокировки бюджета')
            try:
                acquire();break
            except OSError as exc:
                if exc.errno not in {errno.EACCES,errno.EAGAIN}:raise
                time.sleep(min(.02,left))
        try:yield
        finally:
            handle.seek(0);release()
