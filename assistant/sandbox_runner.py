"""Runs INSIDE Docker. No host paths, credentials or Docker socket are available."""
import base64
import json
import os
import shutil
import stat
import subprocess
import sys
import threading
from pathlib import Path

LIMIT=128_000
TOTAL=16_000_000


def main():
    command,shell,timeout=json.loads(sys.argv[1])
    root=Path('/workspace')
    for source in Path('/input').rglob('*'):
        destination=root/source.relative_to('/input')
        if source.is_dir(): destination.mkdir(parents=True,exist_ok=True)
        else: shutil.copyfile(source,destination)
    argv=['pwsh','-NoProfile','-NonInteractive','-Command',command] if shell=='pwsh' else ['sh','-c',command]
    process=subprocess.Popen(argv,cwd=root,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,start_new_session=True)
    output=bytearray(); overflow=threading.Event()
    def drain():
        while True:
            block=process.stdout.read1(8192)
            if not block: return
            if len(output)+len(block)>65536:
                overflow.set(); process.kill(); return
            output.extend(block)
    reader=threading.Thread(target=drain,daemon=True);reader.start()
    try: process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill();process.wait();raise TimeoutError('Лимит времени sandbox')
    finally:
        # Stop grandchildren before inspecting output files; they cannot race the export.
        try: os.killpg(process.pid,9)
        except ProcessLookupError: pass
        reader.join(timeout=1)
    if overflow.is_set(): raise ValueError('Вывод shell превышает 64 KB')
    files={};total=0;entries=0
    for directory,dirs,names in os.walk(root,followlinks=False):
        entries+=len(dirs)+len(names)
        if entries>2048: raise ValueError('Слишком много объектов sandbox')
        dirs[:]=[d for d in dirs if not Path(directory,d).is_symlink()]
        for name in names:
            p=Path(directory,name);info=p.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1: raise ValueError('Небезопасный результат sandbox')
            if info.st_size>LIMIT: raise ValueError('Файл sandbox превышает 128 KB')
            data=p.read_bytes();total+=len(data)
            if total>TOTAL or len(files)>=512: raise ValueError('Превышена квота sandbox')
            files[p.relative_to(root).as_posix()]=base64.b64encode(data).decode('ascii')
    print(json.dumps({'exit_code':process.returncode,'output':output.decode(errors='replace'),'files':files}))


if __name__=='__main__':
    try: main()
    except Exception as exc:
        print(json.dumps({'error':'Sandbox: превышен лимит или получен небезопасный результат','error_type':type(exc).__name__}))
        sys.exit(1)
