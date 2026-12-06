"""Credential requests never redirect; public HTTPS connects to a validated IP."""
import http.client
import ipaddress
import json
import socket
import queue
import threading
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from .security import remaining_timeout


_dns_slots=threading.BoundedSemaphore(4)


def resolve_addresses(host,port,timeout=12):
    # A stalled OS resolver must not hold the agent lock indefinitely or spawn unbounded threads.
    timeout=remaining_timeout(timeout)
    if not _dns_slots.acquire(blocking=False):raise OSError('Лимит параллельных DNS-запросов')
    answer=queue.Queue(maxsize=1)
    def lookup():
        try:answer.put((True,socket.getaddrinfo(host,port,type=socket.SOCK_STREAM)))
        except Exception as exc:answer.put((False,exc))
        finally:_dns_slots.release()
    threading.Thread(target=lookup,daemon=True,name='agent-dns').start()
    try:ok,result=answer.get(timeout=timeout)
    except queue.Empty:raise TimeoutError('Лимит DNS-запроса') from None
    if not ok:raise result
    return result


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if fp is not None:fp.close()
        raise urllib.error.HTTPError(req.full_url, code, 'Перенаправление запрещено', headers, None)


def safe_open(request, timeout=20):
    timeout=remaining_timeout(timeout)
    url = request.full_url if isinstance(request, urllib.request.Request) else request
    p = urllib.parse.urlsplit(url)
    if p.scheme not in {'http','https'} or not p.hostname or p.username or p.password or any(ord(c)<32 for c in url):
        raise ValueError('Некорректный HTTP(S) URL')
    if p.scheme=='http' and isinstance(request,urllib.request.Request) and any(k.lower() in {'authorization','x-subscription-token'} for k,_ in request.header_items()):
        if p.hostname not in {'localhost','127.0.0.1','::1','host.docker.internal'}:
            raise ValueError('Передача ключей требует HTTPS; HTTP разрешён только локальным сервисам')
    # No environment proxy can receive credentials or turn a local service into a remote hop.
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect()).open(request, timeout=timeout)


def read_body(response, limit=2_000_000, timeout=20):
    if not isinstance(response,http.client.HTTPResponse):
        body=response.read(limit+1)
        if len(body)>limit: raise ValueError('Ответ превышает допустимый размер')
        return body
    deadline=time.monotonic()+remaining_timeout(timeout)
    chunks=[];size=0
    while True:
        left=deadline-time.monotonic()
        if left<=0: raise TimeoutError('Лимит чтения HTTP-ответа')
        sock=getattr(getattr(getattr(response,'fp',None),'raw',None),'_sock',None)
        if sock is not None:
            try:sock.settimeout(left)
            except OSError:pass
        chunk=response.read1(min(65536,limit+1-size))
        if not chunk:break
        size+=len(chunk)
        if size>limit:raise ValueError('Ответ превышает допустимый размер')
        chunks.append(chunk)
    return b''.join(chunks)


def read_json(response, limit=2_000_000):
    return json.loads(read_body(response,limit))


def public_addresses(url,timeout=12):
    p = urllib.parse.urlsplit(url)
    if (p.scheme!='https' or not p.hostname or p.username or p.password or p.port not in {None,443}
            or any(ord(c)<33 for c in url) or '%' in p.hostname):
        raise ValueError('Требуется публичный HTTPS URL без учётных данных')
    addresses = resolve_addresses(p.hostname,443,timeout)
    if not addresses or any(not ipaddress.ip_address(a[4][0]).is_global or ipaddress.ip_address(a[4][0]).is_multicast or ipaddress.ip_address(a[4][0]).is_reserved for a in addresses):
        raise ValueError('Локальные и служебные адреса запрещены')
    return p, addresses


class PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host, addresses, timeout):
        super().__init__(host,443,timeout=timeout,context=ssl.create_default_context())
        self.addresses=addresses

    def connect(self):
        last=None
        deadline=time.monotonic()+self.timeout
        for family, kind, proto, _, sockaddr in self.addresses:
            left=deadline-time.monotonic()
            if left<=0: raise TimeoutError('Лимит соединения HTTPS')
            sock=socket.socket(family,kind,proto)
            sock.settimeout(left)
            try:
                sock.connect(sockaddr)  # Exact validated sockaddr: no second DNS lookup.
                self.sock=self._context.wrap_socket(sock,server_hostname=self.host)
                return
            except OSError as exc:
                last=exc; sock.close()
        raise OSError('Не удалось соединиться с проверенным публичным адресом') from last


def read_public_page(url, limit=2_000_000, timeout=12):
    deadline=time.monotonic()+remaining_timeout(timeout)
    for _ in range(5):
        left=deadline-time.monotonic()
        if left<=0:raise TimeoutError('Лимит HTTP-запроса')
        p, addresses=public_addresses(url,timeout=left)
        remaining=deadline-time.monotonic()
        if remaining<=0: raise TimeoutError('Лимит HTTP-запроса')
        conn=PinnedHTTPSConnection(p.hostname,addresses,remaining)
        try:
            conn.request('GET',urllib.parse.urlunsplit(('', '',p.path or '/',p.query,'')),
                         headers={'User-Agent':'PersonalAgentLab/1.0','Accept':'text/html,application/xhtml+xml','Accept-Encoding':'identity'})
            response=conn.getresponse()
            if response.status in {301,302,303,307,308}:
                location=response.getheader('Location')
                if not location: raise ValueError('Перенаправление без Location')
                url=urllib.parse.urljoin(url,location)
                continue
            if response.status>=400:
                raise urllib.error.HTTPError(url,response.status,'HTTP error',response.headers,None)
            chunks=[]; size=0
            while True:
                remaining=deadline-time.monotonic()
                if remaining<=0: raise TimeoutError('Лимит HTTP-запроса')
                sock=conn.sock or getattr(getattr(getattr(response,'fp',None),'raw',None),'_sock',None)
                if sock is not None:
                    try:sock.settimeout(remaining)
                    except OSError:pass
                chunk=response.read1(min(65536,limit+1-size))
                if not chunk: break
                size+=len(chunk)
                if size>limit: raise ValueError('Ответ превышает 2 MB')
                chunks.append(chunk)
            return b''.join(chunks).decode(response.headers.get_content_charset() or 'utf-8',errors='replace'),url
        finally: conn.close()
    raise ValueError('Слишком много перенаправлений')
