from .http_security import safe_open, read_json
import contextvars
import json
import threading
import time
import uuid
import urllib.request
from contextlib import contextmanager

_current = contextvars.ContextVar("span", default=None)


class Telemetry:
    def __init__(self, state, endpoint=""):
        state.mkdir(parents=True, exist_ok=True)
        self.path, self.endpoint = state / "traces.jsonl", endpoint
        self.lock = threading.Lock()

    def log(self, event, **fields):
        with self.lock:
            if self.path.exists() and self.path.stat().st_size>=2_000_000:
                self.path.replace(self.path.with_suffix('.jsonl.1'))
            with self.path.open('a',encoding='utf-8') as f:
                f.write(json.dumps({"time": time.time(), "event": event, **fields}, ensure_ascii=False) + "\n")

    @contextmanager
    def span(self, name, **attributes):
        parent = _current.get()
        trace = parent[0] if parent else uuid.uuid4().hex
        span = uuid.uuid4().hex[:16]
        token = _current.set((trace, span))
        start = time.time_ns()
        error = False
        try:
            yield trace
        except BaseException:
            error = True
            raise
        finally:
            end = time.time_ns()
            _current.reset(token)
            self.log("span", trace_id=trace, span_id=span, parent_id=parent[1] if parent else None,
                     name=name, duration_ms=(end-start)/1e6, error=error, **attributes)
            if self.endpoint:
                data = {"resourceSpans": [{"resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "personal-agent"}}]},
                    "scopeSpans": [{"scope": {"name": "personal-agent"}, "spans": [{
                        "traceId": trace, "spanId": span, "parentSpanId": parent[1] if parent else "",
                        "name": name, "kind": 1, "startTimeUnixNano": str(start), "endTimeUnixNano": str(end),
                        "status": {"code": 2 if error else 1},
                        "attributes": [{"key": k, "value": {"stringValue": str(v)}} for k, v in attributes.items()]
                    }]}]}]}
                try:
                    req = urllib.request.Request(self.endpoint, json.dumps(data).encode(), {"Content-Type": "application/json"})
                    with safe_open(req, timeout=2) as response:
                        response.read(1024)
                except Exception as exc:
                    self.log("otlp_export_failed", error=type(exc).__name__)
