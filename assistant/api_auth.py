"""Per-owner local API credential. Never expose it through an HTTP endpoint."""
import os
import secrets
import stat


def read_api_token(state):
    path=state/'api-token'
    if os.name!='posix':
        if path.exists():raise ValueError('Для нативного Windows CLI задайте AGENT_API_TOKEN; backend запускается в WSL2')
        return ''
    try:fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    except FileNotFoundError:return ''
    try:
        info=os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or info.st_size>256
                or info.st_mode & 0o077 or info.st_uid!=os.getuid()):
            raise PermissionError('Файл API-токена должен принадлежать владельцу и иметь права 0600')
        token=os.read(fd,257).decode('ascii').strip()
        if not 32<=len(token)<=128 or not all(c.isalnum() or c in '-_' for c in token):
            raise ValueError('Некорректный файл API-токена; восстановите его перед запуском')
        return token
    finally:os.close(fd)


def ensure_api_token(config):
    if config.api_token:return
    existing=read_api_token(config.state)
    if existing:
        config.api_token=existing;return
    config.state.mkdir(parents=True,mode=0o700,exist_ok=True)
    try:fd=os.open(config.state/'api-token',os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    except FileExistsError:
        config.api_token=read_api_token(config.state);return
    token=secrets.token_urlsafe(32)
    try:
        data=(token+'\n').encode('ascii')
        if os.write(fd,data)!=len(data):raise OSError('Не удалось сохранить API-токен')
        os.fsync(fd)
    finally:os.close(fd)
    config.api_token=token
