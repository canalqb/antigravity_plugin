"""Servidor MCP local (stdio) que expoe o gateway do Antigravity CanalQb ao Claude.

Permite que o Claude Desktop logado na conta online use os modelos do nosso
gateway dentro da conversa, sem sair da conta e sem expor credenciais.
"""
from __future__ import annotations

import json
import sys
import urllib.request
from typing import Any

from . import paths, providers, proxy_manager

PROTOCOL_VERSION = "2024-11-05"
MAX_PROMPT_CHARS = 20000
MAX_MAX_TOKENS = 8192
HTTP_TIMEOUT = 120

TOOLS = [
    {
        "name": "list_gateway_models",
        "description": "Lista os modelos disponiveis no gateway local do Antigravity CanalQb (chat).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "filter": {"type": "string", "description": "Filtro por nome do modelo ou fornecedor"},
                "limit": {"type": "integer", "description": "Quantidade maxima (padrao 30, maximo 100)", "default": 30},
            },
        },
    },
    {
        "name": "ask_gateway_model",
        "description": "Consulta um modelo especifico do gateway local do Antigravity CanalQb.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "model": {"type": "string", "description": "ID externo exato do modelo (use list_gateway_models)"},
                "prompt": {"type": "string", "description": "Texto da solicitacao (maximo 20000 caracteres)"},
                "system": {"type": "string", "description": "Instrucao de sistema opcional"},
                "max_tokens": {"type": "integer", "description": "Limite de tokens de saida (padrao 1024)", "default": 1024},
            },
            "required": ["model", "prompt"],
        },
    },
    {
        "name": "gateway_status",
        "description": "Informa se o gateway local esta ativo e quantos modelos/provedores oferece.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


def _text_result(text: str, is_error: bool = False) -> dict:
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def _gateway_url() -> str:
    return "http://127.0.0.1:%d/v1/chat/completions" % proxy_manager.get_web_port()


def list_gateway_models(args: dict) -> dict:
    filt = str(args.get("filter") or "").strip().lower()
    try:
        limit = max(1, min(100, int(args.get("limit") or 30)))
    except (TypeError, ValueError):
        limit = 30
    rows = []
    for m in providers.list_gateway_models():
        ext = m.get("external_model_id") or ""
        prov = m.get("provider_name") or m.get("provider_id") or ""
        if filt and filt not in ext.lower() and filt not in prov.lower():
            continue
        rows.append({"id": ext, "provider": prov, "display_name": m.get("display_name") or ext})
        if len(rows) >= limit:
            break
    return _text_result(json.dumps({"total_exibidos": len(rows), "modelos": rows}, ensure_ascii=False, indent=2))


def ask_gateway_model(args: dict) -> dict:
    model = str(args.get("model") or "").strip()
    prompt = str(args.get("prompt") or "").strip()
    if not model or not prompt:
        return _text_result("Informe 'model' e 'prompt'.", True)
    if len(prompt) > MAX_PROMPT_CHARS:
        return _text_result("O prompt excede o limite de %d caracteres." % MAX_PROMPT_CHARS, True)
    try:
        max_tokens = max(1, min(MAX_MAX_TOKENS, int(args.get("max_tokens") or 1024)))
    except (TypeError, ValueError):
        max_tokens = 1024
    resolved = providers.resolve_gateway_model(model)
    if not resolved:
        return _text_result("Modelo nao encontrado no gateway: %s" % model, True)
    messages: list[dict] = []
    system = args.get("system")
    if isinstance(system, str) and system.strip():
        messages.append({"role": "system", "content": system.strip()[:MAX_PROMPT_CHARS]})
    messages.append({"role": "user", "content": prompt})
    payload = json.dumps({
        "model": resolved.get("external_model_id") or model,
        "messages": messages,
        "max_tokens": max_tokens,
    }, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(_gateway_url(), data=payload,
                                 headers={"Content-Type": "application/json", "X-CQb-Model-Id": resolved["id"]},
                                 method="POST")
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r:
            data = json.loads(r.read().decode("utf-8", "replace"))
        choice = (data.get("choices") or [{}])[0]
        content = (choice.get("message") or {}).get("content") or ""
        return _text_result(str(content))
    except Exception as exc:
        return _text_result("Falha ao consultar o gateway: %s" % type(exc).__name__, True)


def gateway_status(_args: dict) -> dict:
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/api/status" % proxy_manager.get_web_port(),
                                    timeout=8) as r:
            data = json.loads(r.read().decode("utf-8", "replace"))
        counts = data.get("counts") or {}
        return _text_result(json.dumps({"online": True, "modelos": counts.get("models_active"),
                                        "provedores": counts.get("providers")}, ensure_ascii=False))
    except Exception:
        return _text_result(json.dumps({"online": False}, ensure_ascii=False))


def handle_message(msg: dict) -> dict | None:
    method = msg.get("method")
    params = msg.get("params") or {}
    mid = msg.get("id")
    if method == "initialize":
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "antigravity-canalqb", "version": paths.version()},
        }}
    if method in ("notifications/initialized", "initialized"):
        return None
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}}
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        if not isinstance(args, dict):
            args = {}
        if name == "list_gateway_models":
            result = list_gateway_models(args)
        elif name == "ask_gateway_model":
            result = ask_gateway_model(args)
        elif name == "gateway_status":
            result = gateway_status(args)
        else:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "Ferramenta desconhecida"}}
        return {"jsonrpc": "2.0", "id": mid, "result": result}
    if mid is not None:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "Metodo nao suportado"}}
    return None


def _read_messages(stream):
    """Le mensagens JSON-RPC em stdio com framing Content-Length ou JSONL."""
    buf = b""
    while True:
        chunk = stream.read1(4096) if hasattr(stream, "read1") else stream.read(4096)
        if not chunk:
            break
        buf += chunk
        while True:
            if buf.startswith(b"Content-Length:"):
                head, sep, rest = buf.partition(b"\r\n\r\n")
                if not sep:
                    break
                try:
                    length = int(head.split(b"Content-Length:", 1)[1].strip().split(b"\n")[0])
                except ValueError:
                    buf = rest
                    break
                if len(rest) < length:
                    break
                body, buf = rest[:length], rest[length:]
                try:
                    yield json.loads(body.decode("utf-8", "replace"))
                except Exception:
                    pass
                continue
            line, sep, rest = buf.partition(b"\n")
            if not sep:
                break
            buf = rest
            line = line.strip()
            if line:
                try:
                    yield json.loads(line.decode("utf-8", "replace"))
                except Exception:
                    pass


def main() -> int:
    for msg in _read_messages(sys.stdin.buffer):
        if not isinstance(msg, dict):
            continue
        reply = handle_message(msg)
        if reply is not None:
            data = json.dumps(reply, ensure_ascii=False).encode("utf-8")
            sys.stdout.buffer.write(b"Content-Length: %d\r\n\r\n" % len(data) + data)
            sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
