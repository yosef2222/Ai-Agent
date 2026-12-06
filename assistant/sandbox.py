import base64
import json
import os
import subprocess
import tempfile
import threading
import uuid
from pathlib import Path
from .files import Files
from .security import WIRE_LIMIT, protected_path, remaining_timeout


def bounded_run(argv, timeout, limit=WIRE_LIMIT):
    process=subprocess.Popen(argv,stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
    output=bytearray();overflow=threading.Event()
    def drain():
        while True:
            chunk=process.stdout.read1(65536)
            if not chunk: return
            if len(output)+len(chunk)>limit:
                overflow.set();process.kill();return
            output.extend(chunk)
    reader=threading.Thread(target=drain,daemon=True);reader.start()
    try:
        process.wait(timeout=timeout)
        reader.join(timeout=2)
        if reader.is_alive() or overflow.is_set(): raise ValueError('Вывод процесса превышает лимит')
        return process.returncode,bytes(output)
    except BaseException:
        if process.poll() is None: process.kill()
        process.wait(timeout=3)
        raise
    finally: process.stdout.close()


class Sandbox:
    def __init__(self, config):
        self.config=config
        self.files=Files(config.root)
        self.snapshots=[]
        self.containers=[]

    def snapshot(self):
        temporary=tempfile.TemporaryDirectory(prefix='agent-input-')
        try:
            for path,_ in self.files.inventory():
                target=Path(temporary.name,path)
                target.parent.mkdir(parents=True,exist_ok=True)
                target.write_bytes(self.files.read_bytes(path))
            return temporary
        except BaseException:
            temporary.cleanup();raise

    def base_command(self, name):
        return ['docker','run','--rm','--name',name,'--log-driver=none','--network=none','--read-only',
            '--cap-drop=ALL','--security-opt=no-new-privileges','--pids-limit=64',
            '--memory=256m','--memory-swap=256m','--cpus=1','--user',f"{getattr(os,'getuid',lambda:1000)()}:{getattr(os,'getgid',lambda:1000)()}",
            '--tmpfs','/tmp:rw,noexec,nosuid,size=32m','--workdir','/workspace']

    def remove(self,name):
        try: bounded_run(['docker','rm','-f',name],10,65536)
        except Exception: pass

    def run(self, command, shell='sh', timeout=20):
        if shell not in {'sh','pwsh'}: raise ValueError('shell: sh или pwsh')
        timeout=min(max(int(timeout),1),60,remaining_timeout(60))
        name='agent-job-'+uuid.uuid4().hex[:12]
        with self.snapshot() as source:
            argv=self.base_command(name)+['--tmpfs','/workspace:rw,nosuid,size=64m,mode=1777',
                '--mount',f'type=bind,source={source},target=/input,readonly',
                '--mount',f'type=bind,source={Path(__file__).with_name("sandbox_runner.py")},target=/agent-runner.py,readonly',
                self.config.sandbox_image,'python3','/agent-runner.py',json.dumps([command,shell,timeout])]
            try:
                code,body=bounded_run(argv,timeout+5)
                if code:
                    try: error=json.loads(body)
                    except ValueError: error={}
                    if error.get('error_type')=='TimeoutExpired' or error.get('error_type')=='TimeoutError':
                        raise TimeoutError('Лимит времени sandbox истёк; контейнер остановлен')
                    raise RuntimeError('Sandbox завершился с ошибкой; проверьте Docker, образ и ограничения')
                result=json.loads(body)
                if not isinstance(result,dict) or not isinstance(result.get('files'),dict): raise ValueError('Некорректный результат sandbox')
                # Validate the WHOLE export before publishing any file; never extract archives.
                decoded={}
                for path,encoded in result['files'].items():
                    if protected_path(path): continue
                    self.files._parts(path,write=True)
                    data=base64.b64decode(encoded,validate=True)
                    if len(data)>128_000: raise ValueError('Файл sandbox превышает лимит')
                    decoded[path]=data
                if len(decoded)>512 or sum(map(len,decoded.values()))>16_000_000: raise ValueError('Квота sandbox')
                # Host files may have been edited by the owner while the container ran.
                baseline={p.relative_to(source).as_posix():p.read_bytes() for p in Path(source).rglob('*') if p.is_file() and not protected_path(p.relative_to(source))}
                removed=set(baseline)-set(decoded)
                for path in set(decoded)|removed:
                    try: current=self.files.read_bytes(path)
                    except FileNotFoundError: current=None
                    if current!=baseline.get(path): raise ValueError('Workspace изменился во время выполнения; результаты не применены')
                current=dict(self.files.inventory())
                total=sum(current.values())-sum(current.get(p,0) for p in removed|set(decoded))+sum(map(len,decoded.values()))
                count=len(set(current)-removed|set(decoded))
                if total>16_000_000 or count>512: raise ValueError('Квота workspace')
                for path in removed: self.files.delete(path)
                changed=[]
                for path,data in decoded.items():
                    try: same=self.files.read_bytes(path)==data
                    except FileNotFoundError: same=False
                    if not same:
                        self.files.write_bytes(path,data);changed.append(path)
                return {'exit_code':result['exit_code'],'output':str(result['output'])[:16000],'files_written':changed,'files_deleted':sorted(removed)}
            except FileNotFoundError:
                raise RuntimeError('Установите Docker и соберите Dockerfile.sandbox') from None
            except subprocess.TimeoutExpired:
                raise TimeoutError('Лимит времени sandbox истёк; контейнер остановлен') from None
            finally: self.remove(name)

    def mcp_command(self, command):
        snapshot=self.snapshot();self.snapshots.append(snapshot)
        name='agent-mcp-'+uuid.uuid4().hex[:12];self.containers.append(name)
        return self.base_command(name)+['-i','--mount',f'type=bind,source={snapshot.name},target=/workspace,readonly',self.config.sandbox_image,*command]

    def close(self):
        for name in self.containers: self.remove(name)
        self.containers.clear()
        for snapshot in self.snapshots: snapshot.cleanup()
        self.snapshots.clear()
