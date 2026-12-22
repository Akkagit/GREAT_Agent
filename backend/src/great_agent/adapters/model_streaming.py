"""Task-local SSE previews with complete envelopes for existing domain validation.

The wire request streams; AgentScope deliberately consumes the aggregated JSON.
Preview events are incremental and never authorize tools or commit an answer.
"""
from __future__ import annotations

import asyncio
import codecs
from contextlib import contextmanager
from contextvars import ContextVar
import json
import time
from uuid import uuid4

import httpx

from great_agent.adapters.model_provider import ModelProviderError


_preview = ContextVar("great_model_preview", default=None)
_MAX_EVENT_CHARS = 1_000_000
_MAX_OUTPUT_CHARS = 1_000_000


@contextmanager
def model_preview(emit, format="text"):
    """Bind before create_task: child tasks inherit this isolated context."""
    if format not in {"text", "json"}:
        raise ValueError("unsupported model preview format")
    token = _preview.set((emit, format))
    try:
        yield
    finally:
        _preview.reset(token)


async def _events(response):
    # Strict incremental UTF-8, CR/LF/CRLF, comments and multiline SSE data.
    decoder = codecs.getincrementaldecoder("utf-8")("strict")
    line, parts, size = [], [], 0
    skip_lf, first = False, True

    def accept_line():
        nonlocal line, parts, size
        value = "".join(line)
        line = []
        if not value:
            data = "\n".join(parts) if parts else None
            parts, size = [], 0
            return data
        if value.startswith("data:"):
            parts.append(value[5:].removeprefix(" "))
        elif value == "data":
            parts.append("")
        return None

    try:
        async for block in response.aiter_bytes():
            for char in decoder.decode(block):
                if first:
                    first = False
                    if char == "\ufeff":
                        continue
                if skip_lf:
                    skip_lf = False
                    if char == "\n":
                        continue
                if char in "\r\n":
                    data = accept_line()
                    skip_lf = char == "\r"
                    if data is not None:
                        yield data
                else:
                    line.append(char)
                    size += 1
                    if size > _MAX_EVENT_CHARS:
                        raise ModelProviderError("model stream event too large")
        decoder.decode(b"", final=True)
    except UnicodeDecodeError:
        raise ModelProviderError("model stream contains invalid UTF-8") from None
    if line or parts:
        raise ModelProviderError("model stream ended inside an event")


def _string(value):
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ModelProviderError("invalid model text delta")
    return value


async def send_with_preview(client, request):
    binding = _preview.get()
    if binding is None:
        return await client.send(request, stream=True)
    emit, format = binding
    payload = json.loads(request.content)
    payload["stream"] = True
    if request.url.host in {'api.openai.com', 'open.bigmodel.cn', 'api.deepseek.com'}:
        payload['stream_options'] = {'include_usage': True}
    # Do not retry unsupported streaming options: physical requests are budgeted.
    wire = httpx.Request(
        request.method, request.url,
        headers={k: v for k, v in request.headers.items()
                 if k.lower() not in {"content-length", "transfer-encoding"}},
        content=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        extensions=request.extensions,
    )
    response = await client.send(wire, stream=True)
    if not response.is_success:
        return response  # Existing boundaries handle HTTP errors and accounting.

    stream_id = uuid4().hex  # Preview identity, independent of research audit IDs.
    metadata = {"id": "chatcmpl-" + stream_id, "created": int(time.time()),
                "model": payload.get("model", ""), "object": "chat.completion"}
    message = {"role": "assistant", "content": "", "reasoning_content": ""}
    calls, usage, finish, done = {}, None, None, False
    pending = {"reasoning": "", "content": ""}
    due, total = None, 0
    reader, events = None, _events(response)
    loop = asyncio.get_running_loop()

    async def flush():
        nonlocal due
        if any(pending.values()):
            await emit({"call_id": stream_id, "format": format, **pending})
            pending.update(reasoning="", content="")
        due = None

    try:
        if response.headers.get("content-type", "").split(";")[0].strip().lower() != "text/event-stream":
            raise ModelProviderError("provider did not return SSE")
        # Even a tool-only request starts a new preview, replacing the old draft.
        await emit({"call_id": stream_id, "format": format, **pending})
        reader = asyncio.create_task(anext(events))
        while True:
            ready, _ = await asyncio.wait(
                {reader}, timeout=None if due is None else max(0, due - loop.time()))
            if not ready:
                await flush()
                continue
            try:
                raw = reader.result()
            except StopAsyncIteration:
                break
            reader = None
            if raw.strip() == "[DONE]":
                done = True
                break
            try:
                chunk = json.loads(raw)
            except (ValueError, TypeError):
                raise ModelProviderError("invalid model stream JSON") from None
            if not isinstance(chunk, dict) or chunk.get("error") is not None:
                raise ModelProviderError("provider stream error")
            from great_agent.monitoring.usage import observe
            observe(chunk)
            for key in ("id", "created", "model", "system_fingerprint", "service_tier"):
                if chunk.get(key) is not None:
                    metadata[key] = chunk[key]
            if chunk.get("usage") is not None:
                usage = chunk["usage"]
                if not isinstance(usage, dict):
                    raise ModelProviderError("invalid model usage")
            choices = chunk.get("choices", [])
            if not isinstance(choices, list) or len(choices) > 1:
                raise ModelProviderError("unsupported stream choices")
            for choice in choices:
                if not isinstance(choice, dict) or choice.get("index", 0) != 0:
                    raise ModelProviderError("unsupported stream choice")
                delta = choice.get("delta")
                delta = {} if delta is None else delta
                if not isinstance(delta, dict) or delta.get("role") not in (None, "assistant"):
                    raise ModelProviderError("invalid stream delta")
                if any(delta.get(k) is not None for k in ("function_call", "audio")):
                    raise ModelProviderError("unsupported stream content")
                text = _string(delta.get("content"))
                thought = _string(delta.get("reasoning_content") or delta.get("reasoning"))
                refusal = _string(delta.get("refusal"))
                tool_deltas = delta.get("tool_calls")
                tool_deltas = [] if tool_deltas is None else tool_deltas
                if not isinstance(tool_deltas, list):
                    raise ModelProviderError("invalid tool deltas")
                if finish is not None and (text or thought or refusal or tool_deltas):
                    raise ModelProviderError("model emitted content after finish")
                reason = choice.get("finish_reason")
                if reason is not None:
                    if not isinstance(reason, str) or (finish is not None and finish != reason):
                        raise ModelProviderError("invalid finish reason")
                    finish = reason
                message["content"] += text
                message["reasoning_content"] += thought
                if refusal:
                    message["refusal"] = message.get("refusal", "") + refusal
                pending["content"] += text
                pending["reasoning"] += thought
                total += len(text) + len(thought) + len(refusal)
                if (text or thought) and due is None:
                    due = loop.time() + .15
                for item in tool_deltas:
                    if not isinstance(item, dict):
                        raise ModelProviderError("invalid tool delta")
                    index = item.get("index")
                    if type(index) is not int or not 0 <= index < 64 or item.get("type") not in (None, "function"):
                        raise ModelProviderError("invalid tool delta")
                    target = calls.setdefault(index, {"id": "", "type": "function",
                        "function": {"name": "", "arguments": ""}})
                    identifier = _string(item.get("id"))
                    target["id"] += identifier
                    total += len(identifier)
                    function = item.get("function")
                    function = {} if function is None else function
                    if not isinstance(function, dict):
                        raise ModelProviderError("invalid tool function")
                    for key in ("name", "arguments"):
                        part = _string(function.get(key))
                        target["function"][key] += part
                        total += len(part)
                if total > _MAX_OUTPUT_CHARS:
                    raise ModelProviderError("model stream exceeds output limit")
            if sum(map(len, pending.values())) >= 1024 or (due is not None and loop.time() >= due):
                await flush()
            reader = asyncio.create_task(anext(events))
        await flush()
        if not done or finish is None:
            raise ModelProviderError("incomplete model stream")
        if calls:
            message["tool_calls"] = [calls[i] for i in sorted(calls)]
            if any(not c["id"] or not c["function"]["name"] for c in message["tool_calls"]):
                raise ModelProviderError("incomplete tool call")
        envelope = {**metadata, "choices": [
            {"index": 0, "message": message, "finish_reason": finish}]}
        if usage is not None:
            envelope["usage"] = usage
        # Refusal/length/tool names remain visible to existing business validation.
        return httpx.Response(response.status_code, json=envelope, request=request)
    finally:
        if reader is not None:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)
        await events.aclose()
        await response.aclose()
