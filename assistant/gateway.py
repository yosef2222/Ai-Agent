"""Only this module may call the model gateway. No agent SDK is used."""
from .http_security import safe_open, read_json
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
                # Persist the maximum charge before any request can reach the provider.
                # A crash or full/unwritable DB must never reset accounting to zero.
                reservation=self._charge(purpose+':reserved',size,limit,reserve)
                try:
                    with safe_open(req, timeout=90) as response:
                        raw = read_json(response)
                    usage=raw.get('usage',{})
                    incoming,outgoing=usage.get('prompt_tokens',size),usage.get('completion_tokens',limit)
                    if any(isinstance(v,bool) or not isinstance(v,int) or not 0<=v<=1_000_000_000 for v in (incoming,outgoing)):
                        raise ValueError('Некорректный usage')
                    result=raw['choices'][0]['message']
                    calls=result.get('tool_calls') or []
                    if result.get('role')!='assistant' or not isinstance(calls,list) or len(calls)>24:
                        raise ValueError('Некорректное сообщение модели')
                    if result.get('content') is not None and not isinstance(result['content'],str):
                        raise ValueError('Некорректный content')
                    for call in calls:
                        function=call['function']
                        if not isinstance(call.get('id'),str) or not isinstance(function.get('name'),str) or not isinstance(function.get('arguments'),str) or len(function['arguments'].encode())>128_000:
                            raise ValueError('Некорректный tool call')
                except Exception:
                    # The reservation is already durable, including after a hard process stop.
                    try:self._settle(reservation,purpose+':uncertain',size,limit,reserve)
                    except Exception:pass
                    raise RuntimeError("LLM-шлюз недоступен или вернул ошибку; проверьте URL, ключ и журнал шлюза") from None
                usage = raw.get("usage", {})
                incoming = usage.get("prompt_tokens", size)
                outgoing = usage.get("completion_tokens", limit)
                cost = (incoming*c.input_price + outgoing*c.output_price)/1e6
                try:self._settle(reservation,purpose,incoming,outgoing,cost)
                except Exception:
                    raise RuntimeError('Ответ получен, но сохранение отчёта завершилось ошибкой. Запрос уже учтён в бюджете; проверьте состояние перед повтором.') from None
                result = raw["choices"][0]["message"]
                return {k: v for k, v in result.items() if k in {"role", "content", "tool_calls"}}
            self._charge(purpose, incoming, outgoing, cost)
            return result

    def _charge(self, purpose, incoming, outgoing, cost):
        ident=uuid.uuid4().hex
        with self.store.connect() as db:
            db.execute("INSERT INTO usage VALUES (?,?,?,?,?,?,?)", (ident,self.config.model,
                purpose,incoming,outgoing,cost,time.time()))
        event='llm_reservation' if purpose.endswith(':reserved') else 'llm_usage'
        self.telemetry.log(event,model=self.config.model,purpose=purpose,
                           input_tokens=incoming,output_tokens=outgoing,cost=cost)
        return ident

    def _settle(self, ident, purpose, incoming, outgoing, cost):
        with self.store.connect() as db:
            changed=db.execute('UPDATE usage SET purpose=?,input_tokens=?,output_tokens=?,cost=? WHERE id=?',
                (purpose,incoming,outgoing,cost,ident)).rowcount
            if changed!=1:raise RuntimeError('Резерв расхода не найден')
        self.telemetry.log('llm_usage',model=self.config.model,purpose=purpose,
            input_tokens=incoming,output_tokens=outgoing,cost=cost)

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
