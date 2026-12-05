"""Minimal native MCP stdio client, JSON-RPC, protocol 2025-06-18."""
import json
import queue
import subprocess
import threading
import time


class MCPClient:
    def __init__(self, command, timeout=10):
        self.timeout, self.counter = timeout, 0
        self.lock = threading.Lock()
        self.messages = queue.Queue(maxsize=256)
        self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, encoding="utf-8", bufsize=1)
        def reader():
            try:
                for line in self.process.stdout:
                    self.messages.put(json.loads(line), timeout=1)
            except Exception:
                pass
            finally:
                try:
                    self.messages.put(None, timeout=1)
                except queue.Full:
                    pass
        threading.Thread(target=reader, daemon=True).start()
        try:
            result = self.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                "clientInfo": {"name": "personal-agent", "version": "1.0"}})
            if result.get("protocolVersion") not in {"2025-06-18", "2025-03-26", "2024-11-05"}:
                raise RuntimeError("Несовместимая версия MCP")
            self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        except BaseException:
            self.close()
            raise

    def send(self, message):
        self.process.stdin.write(json.dumps(message) + "\n")
        self.process.stdin.flush()

    def request(self, method, params=None):
        with self.lock:
            self.counter += 1
            ident = self.counter
            self.send({"jsonrpc": "2.0", "id": ident, "method": method, "params": params or {}})
            deadline = time.monotonic() + self.timeout
            while True:
                try:
                    message = self.messages.get(timeout=max(.001, deadline-time.monotonic()))
                except queue.Empty:
                    raise TimeoutError("MCP request timeout") from None
                if message is None:
                    raise RuntimeError("MCP server disconnected")
                if "method" in message and "id" in message:
                    if message['method'] == "ping":
                        self.send({"jsonrpc": "2.0", "id": message['id'], "result": {}})
                    else:
                        self.send({"jsonrpc": "2.0", "id": message['id'], "error": {"code": -32601, "message": "Unsupported client method"}})
                if message.get("id") == ident and "method" not in message:
                    if "error" in message:
                        raise RuntimeError(str(message['error']))
                    return message.get("result", {})
                if time.monotonic() >= deadline:
                    raise TimeoutError("MCP request timeout")

    def tools(self):
        result, cursor = [], None
        for _ in range(20):
            page = self.request("tools/list", {"cursor": cursor} if cursor else {})
            result.extend(page.get("tools", []))
            cursor = page.get("nextCursor")
            if not cursor:
                return result
        raise RuntimeError("Too many MCP tools pages")

    def call(self, name, arguments):
        return self.request("tools/call", {"name": name, "arguments": arguments})

    def close(self):
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=3)
        for stream in (self.process.stdin, self.process.stdout):
            if stream:
                stream.close()
