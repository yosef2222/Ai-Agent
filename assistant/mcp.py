"""Bounded MCP stdio client; one deadline covers writes and response reads."""
import json
import os
import queue
import select
import subprocess
import threading
import time
from .security import remaining_timeout

MESSAGE_LIMIT=262144


class MCPClient:
    def __init__(self, command, timeout=10, on_close=None):
        self.timeout,self.counter=timeout,0
        self.on_close=on_close
        self.lock=threading.Lock()
        self.messages=queue.Queue(maxsize=8)
        self.reader_failed=threading.Event()
        self.process=subprocess.Popen(command,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
        os.set_blocking(self.process.stdin.fileno(),False)
        def reader():
            try:
                while True:
                    line=self.process.stdout.readline(MESSAGE_LIMIT+1)
                    if not line:break
                    if len(line)>MESSAGE_LIMIT or not line.endswith(b'\n'):raise ValueError('MCP frame limit')
                    message=json.loads(line.decode('utf-8'))
                    if not isinstance(message,dict) or message.get('jsonrpc')!='2.0':raise ValueError('Invalid JSON-RPC frame')
                    self.messages.put(message,timeout=.1)
            except Exception:
                self.reader_failed.set()
                if self.process.poll() is None:
                    try:self.process.terminate()
                    except ProcessLookupError:pass
            finally:
                try:self.messages.put(None,timeout=.1)
                except queue.Full:pass
        threading.Thread(target=reader,daemon=True).start()
        try:
            result=self.request('initialize',{'protocolVersion':'2025-06-18','capabilities':{},'clientInfo':{'name':'personal-agent','version':'1.0'}})
            if not isinstance(result,dict) or result.get('protocolVersion') not in {'2025-06-18','2025-03-26','2024-11-05'}:
                raise RuntimeError('Несовместимая версия MCP')
            self.send({'jsonrpc':'2.0','method':'notifications/initialized'})
        except BaseException:
            self.close();raise

    def send(self,message,deadline=None):
        data=(json.dumps(message,allow_nan=False)+'\n').encode('utf-8')
        if len(data)>MESSAGE_LIMIT:raise ValueError('MCP request exceeds 256 KB')
        deadline=deadline if deadline is not None else time.monotonic()+remaining_timeout(self.timeout)
        fd=self.process.stdin.fileno();offset=0
        while offset<len(data):
            left=deadline-time.monotonic()
            if left<=0:raise TimeoutError('MCP request write timeout')
            _,ready,_=select.select([],[fd],[],left)
            if not ready:raise TimeoutError('MCP request write timeout')
            try:written=os.write(fd,data[offset:])
            except BlockingIOError:continue
            if written<=0:raise RuntimeError('MCP stdin disconnected')
            offset+=written

    def request(self,method,params=None):
        with self.lock:
            self.counter+=1;ident=self.counter
            deadline=time.monotonic()+remaining_timeout(self.timeout)
            try:
                self.send({'jsonrpc':'2.0','id':ident,'method':method,'params':params or {}},deadline)
                while True:
                    left=deadline-time.monotonic()
                    if left<=0:raise TimeoutError('MCP request timeout')
                    if self.reader_failed.is_set():raise RuntimeError('MCP protocol violation')
                    try:message=self.messages.get(timeout=left)
                    except queue.Empty:raise TimeoutError('MCP request timeout') from None
                    if message is None:raise RuntimeError('MCP server disconnected')
                    if 'method' in message and 'id' in message:
                        if message['method']=='ping':
                            self.send({'jsonrpc':'2.0','id':message['id'],'result':{}},deadline)
                        else:
                            self.send({'jsonrpc':'2.0','id':message['id'],'error':{'code':-32601,'message':'Unsupported client method'}},deadline)
                    if type(message.get('id')) is int and message['id']==ident and 'method' not in message:
                        if 'error' in message:raise RuntimeError(str(message['error']))
                        return message.get('result',{})
            except (TimeoutError,OSError):
                self.close();raise
            except RuntimeError:
                self.close();raise

    def tools(self):
        result,cursor=[],None
        for _ in range(20):
            page=self.request('tools/list',{'cursor':cursor} if cursor else {})
            if not isinstance(page,dict) or not isinstance(page.get('tools',[]),list):raise ValueError('Invalid MCP tools list')
            result.extend(page.get('tools',[]))
            if len(result)>128:raise ValueError('Too many MCP tools')
            cursor=page.get('nextCursor')
            if not cursor:return result
        raise RuntimeError('Too many MCP tools pages')

    def call(self,name,arguments):return self.request('tools/call',{'name':name,'arguments':arguments})

    def close(self):
        if self.process.poll() is None:
            self.process.terminate()
            try:self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill();self.process.wait(timeout=3)
        for stream in (self.process.stdin,self.process.stdout):
            try:stream.close()
            except OSError:pass
        if self.on_close:
            cleanup,self.on_close=self.on_close,None;cleanup()
