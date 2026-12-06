import os
import re
import stat
import threading
import uuid
from contextlib import contextmanager
from pathlib import Path
from .security import FILE_LIMIT, WORKSPACE_LIMIT, FILE_COUNT_LIMIT, secret_path, protected_path


class Files:
    def __init__(self, root):
        if os.open not in os.supports_dir_fd:
            raise RuntimeError('Защищённые файловые операции требуют Linux/macOS; на Windows используйте WSL2.')
        root.mkdir(parents=True, exist_ok=True)
        self.root = root.resolve()
        self.root.chmod(0o700)
        self.lock = threading.RLock()

    def _parts(self, path, write=False):
        path = str(path)
        p = Path(path)
        if '\\' in path or '\x00' in path or p.is_absolute() or '..' in p.parts:
            raise PermissionError('Путь должен находиться внутри workspace')
        if secret_path(path) or (write and protected_path(path)):
            raise PermissionError('Секреты и доверенные правила защищены')
        return p.parts

    def resolve(self, path):
        p = self.root.joinpath(*self._parts(path))
        if not p.resolve().is_relative_to(self.root):
            raise PermissionError('Путь выходит за пределы workspace')
        return p

    @contextmanager
    def _parent(self, path, create=False):
        parts = self._parts(path, write=create)
        if not parts: raise ValueError('Укажите файл')
        fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for part in parts[:-1]:
                if create:
                    try: os.mkdir(part, mode=0o700, dir_fd=fd)
                    except FileExistsError: pass
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                os.close(fd)
                fd = child
            yield fd, parts[-1]
        except OSError as exc:
            if isinstance(exc, FileNotFoundError): raise
            raise PermissionError('Небезопасный файловый путь или ссылка') from None
        finally:
            os.close(fd)

    @staticmethod
    def _regular(info):
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise PermissionError('Разрешены только обычные файлы без hardlink')
        if info.st_size > FILE_LIMIT: raise ValueError('Файл превышает лимит 128 KB')

    def read_bytes(self, path):
        with self.lock, self._parent(path) as (parent, name):
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
            try:
                self._regular(os.fstat(fd))
                with os.fdopen(fd, 'rb', closefd=False) as f: data = f.read(FILE_LIMIT + 1)
                if len(data) > FILE_LIMIT: raise ValueError('Файл превышает лимит 128 KB')
                return data
            finally: os.close(fd)

    def read(self, path):
        return self.read_bytes(path).decode('utf-8')

    def inventory(self):
        result, total, entries = [], 0, 0
        for directory, dirs, names in os.walk(self.root, followlinks=False):
            dirs[:] = [d for d in dirs if not secret_path(Path(directory,d).relative_to(self.root)) and not Path(directory,d).is_symlink()]
            entries += len(dirs) + len(names)
            if entries > 2048: raise ValueError('Слишком много объектов workspace')
            for name in names:
                p = Path(directory,name)
                rel = p.relative_to(self.root).as_posix()
                if secret_path(rel) or p.is_symlink(): continue
                info = p.lstat()
                self._regular(info)
                result.append((rel,info.st_size)); total += info.st_size
                if total > WORKSPACE_LIMIT or len(result)>FILE_COUNT_LIMIT:
                    raise ValueError('Квота workspace: 16 MB / 512 файлов')
        return result

    def write_bytes(self, path, content):
        self._parts(path, write=True)
        if len(content)>FILE_LIMIT: raise ValueError('Файл превышает лимит 128 KB')
        with self.lock:
            items = dict(self.inventory())
            if sum(items.values())-items.get(str(path),0)+len(content)>WORKSPACE_LIMIT or (str(path) not in items and len(items)>=FILE_COUNT_LIMIT):
                raise ValueError('Превышена квота workspace')
            with self._parent(path, create=True) as (parent,name):
                try: self._regular(os.stat(name,dir_fd=parent,follow_symlinks=False))
                except FileNotFoundError: pass
                temporary = '.agent-write-' + uuid.uuid4().hex
                fd = os.open(temporary,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=parent)
                try:
                    with os.fdopen(fd,'wb') as f:
                        f.write(content); f.flush(); os.fsync(f.fileno())
                    os.replace(temporary,name,src_dir_fd=parent,dst_dir_fd=parent)
                finally:
                    try: os.unlink(temporary,dir_fd=parent)
                    except FileNotFoundError: pass
        return {'path':str(path),'bytes':len(content)}

    def write(self, path, content): return self.write_bytes(path,content.encode('utf-8'))

    def delete(self, path):
        self._parts(path,write=True)
        with self.lock,self._parent(path) as (parent,name):
            self._regular(os.stat(name,dir_fd=parent,follow_symlinks=False))
            os.unlink(name,dir_fd=parent)

    def edit(self, path, old, new):
        self._parts(path,write=True)
        with self.lock:
            text = self.read(path)
            if not old or text.count(old)!=1: raise ValueError('old должен встречаться ровно один раз')
            return self.write(path,text.replace(old,new,1))

    def tree(self, path='.', depth=3):
        depth=max(0,min(int(depth),8)); base=self.resolve(path); result=[]
        def visit(p,level):
            for child in sorted(p.iterdir(),key=lambda p:p.name):
                if len(result)>=500: break
                if secret_path(child.relative_to(self.root)): continue
                if child.is_symlink(): result.append('  '*level+child.name+' -> [symlink, skipped]')
                else:
                    result.append('  '*level+child.name+('/' if child.is_dir() else ''))
                    if child.is_dir() and level<depth-1: visit(child,level+1)
        if depth: visit(base,0)
        return '\n'.join(result)

    def instructions(self, path='.'):
        target=self.resolve(path); directory=target if target.is_dir() else target.parent
        chain,current=[self.root],self.root
        for part in directory.relative_to(self.root).parts:
            current/=part; chain.append(current)
        result=[]
        for p in chain:
            try: result.append(f'--- {p.relative_to(self.root)}/AGENTS.md ---\n'+self.read((p/'AGENTS.md').relative_to(self.root)))
            except FileNotFoundError: pass
        return '\n'.join(result)

    def skills(self):
        result=[]
        for path in sorted((self.root/'.skills').glob('*/SKILL.md')):
            text=self.read(path.relative_to(self.root))
            name=re.search(r'^name:\s*(.+)$',text,re.M); desc=re.search(r'^description:\s*(.+)$',text,re.M)
            result.append({'name':name.group(1).strip() if name else path.parent.name,
                'description':desc.group(1).strip() if desc else '', 'path':str(path.relative_to(self.root))})
            if len(result)>=64: break
        return result
