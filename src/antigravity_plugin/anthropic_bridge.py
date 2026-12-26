"""Ponte entre o protocolo Anthropic Messages (/v1/messages) e o gateway OpenAI local.

O Claude Code envia requisicoes em formato Anthropic. Esta ponte traduz entrada e
saida (inclusive streaming SSE) para que todo o roteamento, pool, failover e
catalogo de modelos continuem sendo gerenciados exclusivamente pelo gateway do
Antigravity CanalQb.
"""
from __future__ import annotations

import json
import time
import uuid
from typing import Any, Iterator

_STOP_MAP = {
    "stop": "end_turn",
    "length": "max_tokens",
    "tool_calls": "tool_use",
    "content_filter": "refusal",
}


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if not isinstance(block, dict):
                continue
            kind = block.get("type")
            if kind == "text":
                parts.append(str(block.get("text") or ""))
            elif kind == "tool_result":
                value = block.get("content")
                parts.append(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False))
        return "\n".join(p for p in parts if p)
    return ""


def _tools_to_openai(tools: Any) -> list[dict]:
    result: list[dict] = []
    for tool in tools or []:
        if not isinstance(tool, dict):
            continue
        result.append({
            "type": "function",
            "function": {
                "name": tool.get("name") or "",
                "description": tool.get("description") or "",
                "parameters": tool.get("input_schema") or {"type": "object", "properties": {}},
            },
        })
    return result


def to_openai(body: dict, model_id: str | None = None) -> dict:
    """Converte um corpo Anthropic Messages para OpenAI Chat Completions."""
    messages: list[dict] = []
    system = body.get("system")
    if system:
        messages.append({"role": "system", "content": _text_of(system)})

    pending_tool_results: list[dict] = []
    for item in body.get("messages") or []:
        if not isinstance(item, dict):
            continue
        role = item.get("role") or "user"
        content = item.get("content")
        if role == "user" and isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_result":
                    pending_tool_results.append({
                        "role": "tool",
                        "tool_call_id": block.get("tool_use_id") or "",
                        "content": _text_of(block.get("content")),
                    })
            text = _text_of(content)
            if text:
                messages.extend(pending_tool_results)
                pending_tool_results = []
                messages.append({"role": "user", "content": text})
            continue
        if role == "assistant" and isinstance(content, list):
            text = _text_of(content)
            calls: list[dict] = []
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    calls.append({
                        "id": block.get("id") or ("call_" + uuid.uuid4().hex[:12]),
                        "type": "function",
                        "function": {
                            "name": block.get("name") or "",
                            "arguments": json.dumps(block.get("input") or {}, ensure_ascii=False),
                        },
                    })
            entry: dict = {"role": "assistant", "content": text or None}
            if calls:
                entry["tool_calls"] = calls
            messages.append(entry)
            continue
        messages.append({"role": role, "content": _text_of(content)})
    messages.extend(pending_tool_results)

    out: dict = {"model": model_id or body.get("model"), "messages": messages}
    for key in ("max_tokens", "temperature", "top_p", "stream", "stop_sequences"):
        if key in body:
            out[key] = body[key]
    tools = _tools_to_openai(body.get("tools"))
    if tools:
        out["tools"] = tools
    return out


def from_openai(resp: dict) -> dict:
    """Converte uma resposta OpenAI Chat Completions para Anthropic Messages."""
    choices = resp.get("choices") or []
    choice = choices[0] if choices else {}
    msg = choice.get("message") or {}
    content: list[dict] = []
    if msg.get("reasoning_content"):
        content.append({"type": "thinking", "thinking": str(msg["reasoning_content"])})
    if msg.get("content"):
        content.append({"type": "text", "text": str(msg["content"])})
    for call in msg.get("tool_calls") or []:
        fn = call.get("function") or {}
        raw_args = fn.get("arguments") or "{}"
        try:
            args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
        except Exception:
            args = {}
        content.append({
            "type": "tool_use",
            "id": call.get("id") or ("toolu_" + uuid.uuid4().hex[:12]),
            "name": fn.get("name") or "",
            "input": args,
        })
    usage = resp.get("usage") or {}
    return {
        "id": resp.get("id") or ("msg_" + uuid.uuid4().hex[:16]),
        "type": "message",
        "role": "assistant",
        "model": resp.get("model") or "",
        "content": content,
        "stop_reason": _STOP_MAP.get(choice.get("finish_reason"), "end_turn"),
        "stop_sequence": None,
        "usage": {
            "input_tokens": usage.get("prompt_tokens") or 0,
            "output_tokens": usage.get("completion_tokens") or 0,
        },
    }


def sse_event(event: str, payload: dict) -> bytes:
    return ("event: %s\ndata: %s\n\n" % (event, json.dumps(payload, ensure_ascii=False))).encode("utf-8")


class AnthropicStreamConverter:
    """Converte chunks SSE do OpenAI para eventos SSE do Anthropic Messages."""

    def __init__(self, model: str = ""):
        self.model = model
        self.message_id = "msg_" + uuid.uuid4().hex[:16]
        self.started = False
        self.block_index = -1
        self.block_open = False
        self.input_tokens = 0
        self.output_tokens = 0
        self.stop_reason = "end_turn"

    def _message_start(self) -> bytes:
        return sse_event("message_start", {
            "type": "message_start",
            "message": {
                "id": self.message_id,
                "type": "message",
                "role": "assistant",
                "model": self.model,
                "content": [],
                "stop_reason": None,
                "stop_sequence": None,
                "usage": {"input_tokens": self.input_tokens, "output_tokens": 0},
            },
        })

    def _open_block(self, kind: str, extra: dict | None = None) -> list[bytes]:
        self.block_index += 1
        block = {"type": kind}
        if extra:
            block.update(extra)
        return [
            sse_event("content_block_start", {
                "type": "content_block_start",
                "index": self.block_index,
                "content_block": block,
            })
        ]

    def _close_block(self) -> bytes:
        self.block_open = False
        return sse_event("content_block_stop", {
            "type": "content_block_stop",
            "index": self.block_index,
        })

    def feed(self, raw_line: str) -> list[bytes]:
        """Recebe uma linha SSE do OpenAI e devolve zero ou mais eventos Anthropic."""
        line = raw_line.strip()
        if not line or not line.startswith("data:"):
            return []
        payload = line[5:].strip()
        if not payload or payload == "[DONE]":
            return []
        try:
            chunk = json.loads(payload)
        except Exception:
            return []
        out: list[bytes] = []
        usage = chunk.get("usage") or {}
        if usage.get("prompt_tokens"):
            self.input_tokens = usage["prompt_tokens"]
        if usage.get("completion_tokens"):
            self.output_tokens = usage["completion_tokens"]
        if not self.started:
            self.started = True
            if chunk.get("model"):
                self.model = chunk["model"]
            out.append(self._message_start())
        choices = chunk.get("choices") or []
        choice = choices[0] if choices else {}
        delta = choice.get("delta") or {}
        text = delta.get("content")
        thinking = delta.get("reasoning_content")
        if text or thinking:
            kind = "thinking" if thinking else "text"
            field = "thinking_delta" if thinking else "text_delta"
            want_text = str(thinking if thinking else text)
            if not self.block_open or self._block_kind != kind:
                if self.block_open:
                    out.append(self._close_block())
                out.extend(self._open_block(kind))
                self._block_kind = kind
                self.block_open = True
            out.append(sse_event("content_block_delta", {
                "type": "content_block_delta",
                "index": self.block_index,
                "delta": {"type": field, "text" if kind == "text" else "thinking": want_text},
            }))
        for call in delta.get("tool_calls") or []:
            if self.block_open:
                out.append(self._close_block())
            fn = call.get("function") or {}
            out.extend(self._open_block("tool_use", {
                "id": call.get("id") or ("toolu_" + uuid.uuid4().hex[:12]),
                "name": fn.get("name") or "",
                "input": {},
            }))
            self._block_kind = "tool_use"
            self.block_open = True
            if fn.get("arguments"):
                out.append(sse_event("content_block_delta", {
                    "type": "content_block_delta",
                    "index": self.block_index,
                    "delta": {"type": "input_json_delta", "partial_json": fn["arguments"]},
                }))
        if choice.get("finish_reason"):
            self.stop_reason = _STOP_MAP.get(choice["finish_reason"], "end_turn")
        return out

    def finish(self) -> list[bytes]:
        out: list[bytes] = []
        if not self.started:
            self.started = True
            out.append(self._message_start())
        if self.block_open:
            out.append(self._close_block())
        out.append(sse_event("message_delta", {
            "type": "message_delta",
            "delta": {"stop_reason": self.stop_reason, "stop_sequence": None},
            "usage": {"output_tokens": self.output_tokens},
        }))
        out.append(sse_event("message_stop", {"type": "message_stop"}))
        return out


def iter_anthropic_sse(raw_iter: Iterator[bytes], model: str = "") -> Iterator[bytes]:
    """Converte um fluxo de bytes SSE OpenAI em eventos SSE Anthropic."""
    converter = AnthropicStreamConverter(model)
    pending = b""
    for chunk in raw_iter:
        pending += chunk
        while b"\n" in pending:
            line, pending = pending.split(b"\n", 1)
            for event in converter.feed(line.decode("utf-8", "replace")):
                yield event
    if pending:
        for event in converter.feed(pending.decode("utf-8", "replace")):
            yield event
    for event in converter.finish():
        yield event


def count_tokens(body: dict) -> dict:
    """Estimativa local de tokens para /v1/messages/count_tokens."""
    def _collect(value: Any) -> str:
        if isinstance(value, str):
            return value
        if isinstance(value, list):
            return " ".join(_collect(x) for x in value)
        if isinstance(value, dict):
            return " ".join(_collect(x) for x in value.values())
        return ""

    text = _collect(body.get("system")) + " " + _collect(body.get("messages"))
    return {"input_tokens": max(1, len(text) // 4)}
