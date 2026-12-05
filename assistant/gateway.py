"""Only this module may call the model gateway. No agent SDK is used."""
import json
import threading
import time
import uuid
import urllib.error
import urllib.request
from .runtime import file_mutex


def estimate(value):
    # Conservative UTF-8 upper estimate; reserve space for chat framing.
    return len(json.dumps(value, ensure_ascii=False).encode()) + 64


class Gateway:
    def __init__(self, config, store, telemetry):
        self.config, self.store, self.telemetry = config, store, telemetry
        self.lock = threading.Lock()

    def complete(self, messages, tools=None, purpose="chat", max_tokens=None):
        c = self.config
        limit = max_tokens or c.output_tokens
        size = estimate([messages, tools or []])
        if size + limit > c.context_tokens:
            raise ValueError("Контекст превышает лимит: уменьшите инструкции/описания tools или увеличьте LLM_CONTEXT_TOKENS")
        # Serializes the budget check and charge across all calls in this process.
        with self.lock, file_mutex(c.state / 'llm-budget.lock'), self.telemetry.span("llm", model=c.model, purpose=purpose):
            reserve = (size*c.input_price + limit*c.output_price)/1e6
            if not c.demo and self.store.spend() + reserve > c.budget:
                raise RuntimeError("Исчерпан бюджет LLM_BUDGET_USD (включая резерв ответа)")
            if c.demo:
                result = self._demo(messages, purpose)
                incoming, outgoing, cost = size, estimate(result), 0
            else:
                payload = {"model": c.model, "messages": messages, "max_tokens": limit}
                if tools:
                    payload.update(tools=tools, tool_choice="auto")
                req = urllib.request.Request(c.gateway_url.rstrip("/") + "/chat/completions",
                    json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode(), {"Content-Type": "application/json", "Authorization": "Bearer " + c.gateway_key})
                try:
                    with urllib.request.urlopen(req, timeout=90) as response:
                        raw = json.load(response)
                except Exception:
                    # Ambiguous transport errors can still incur provider cost: charge reservation.
                    self._charge(purpose + ":uncertain", size, limit, reserve)
                    raise RuntimeError("LLM-шлюз недоступен или вернул ошибку; проверьте URL, ключ и журнал шлюза") from None
                usage = raw.get("usage", {})
                incoming = usage.get("prompt_tokens", size)
                outgoing = usage.get("completion_tokens", limit)
                cost = (incoming*c.input_price + outgoing*c.output_price)/1e6
                self._charge(purpose, incoming, outgoing, cost)
                result = raw["choices"][0]["message"]
                return {k: v for k, v in result.items() if k in {"role", "content", "tool_calls"}}
            self._charge(purpose, incoming, outgoing, cost)
            return result

    def _charge(self, purpose, incoming, outgoing, cost):
        with self.store.connect() as db:
            db.execute("INSERT INTO usage VALUES (?,?,?,?,?,?,?)", (uuid.uuid4().hex, self.config.model,
                purpose, incoming, outgoing, cost, time.time()))
        self.telemetry.log("llm_usage", model=self.config.model, purpose=purpose,
                           input_tokens=incoming, output_tokens=outgoing, cost=cost)

    def _demo(self, messages, purpose):
        if purpose == "compaction":
            return {"role": "assistant", "content": "DEMO: сокращённая история (последние события): " + json.dumps(messages[-1], ensure_ascii=False)[-1000:]}
        if messages[-1]["role"] == "tool":
            return {"role": "assistant", "content": "Демонстрационный результат инструмента:\n" + messages[-1]["content"]}
        text = messages[-1].get("content", "")
        # Deterministic native tool-call fixture, explicitly marked as demo.
        name, args = "list_tree", {"path": ".", "depth": 3}
        if text.startswith("/tool "):
            name, _, raw = text[6:].partition(" ")
            args = json.loads(raw or "{}")
        elif "запомни" in text.lower():
            name, args = "memory_save", {"text": text}
        elif "вспомни" in text.lower():
            name, args = "memory_search", {"query": text}
        return {"role": "assistant", "content": None, "tool_calls": [{"id": "call_" + uuid.uuid4().hex,
                "type": "function", "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}]}
