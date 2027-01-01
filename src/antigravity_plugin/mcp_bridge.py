"""Servidor MCP local (stdio) que expoe o gateway do Antigravity CanalQb ao Claude.

Permite que o Claude Desktop logado na conta online use os modelos do nosso
gateway dentro da conversa, sem sair da conta e sem expor credenciais.
"""
from __future__ import annotations

import json
import sys
import urllib.request
from typing import Any

from . import agent_tools, modules, paths, providers, proxy_manager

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

MODULE_MCP_TOOLS: list[tuple[tuple[str, ...], dict[str, Any]]] = [
    (
        ("rtk", "context-mode"),
        {
            "name": "compact_tool_output",
            "description": "Compacta saidas longas de comandos/testes/logs (rtk/context-mode) para economizar tokens e salva o integral na sandbox local.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "text": {"type": "string", "description": "Texto bruto da saida de ferramenta/comando"},
                    "kind": {"type": "string", "description": "Tipo (auto, test, git, build, log)", "default": "auto"},
                    "max_chars": {"type": "integer", "description": "Tamanho maximo da saida compacta", "default": 3500},
                },
                "required": ["text"],
            },
        },
    ),
    (
        ("context-mode",),
        {
            "name": "read_sandbox_output",
            "description": "Le um trecho sob demanda de uma saida integral guardada na sandbox local (context-mode).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "output_id": {"type": "string", "description": "ID devolvido por compact_tool_output"},
                    "offset": {"type": "integer", "default": 0},
                    "length": {"type": "integer", "default": 3000},
                },
                "required": ["output_id"],
            },
        },
    ),
    (
        ("claude-mem",),
        {
            "name": "memory_remember",
            "description": "Salva uma decisao, erro resolvido ou resumo da sessao na memoria local persistente (claude-mem).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "summary": {"type": "string", "description": "Resumo conciso para lembrar nas proximas sessoes"},
                    "project": {"type": "string", "default": "default"},
                    "tags": {"type": "string", "default": ""},
                    "kind": {"type": "string", "default": "decision"},
                },
                "required": ["summary"],
            },
        },
    ),
    (
        ("claude-mem",),
        {
            "name": "memory_recall",
            "description": "Consulta memorias salvas de sessoes anteriores no projeto (claude-mem).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "default": ""},
                    "project": {"type": "string", "default": ""},
                    "limit": {"type": "integer", "default": 8},
                },
            },
        },
    ),
    (
        ("beads",),
        {
            "name": "task_graph",
            "description": "Gerencia o grafo de tarefas com dependencias entre sessoes (beads): create, update, ready ou list.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["ready", "list", "create", "update"], "default": "ready"},
                    "project": {"type": "string", "default": "default"},
                    "task_id": {"type": "string"},
                    "title": {"type": "string"},
                    "status": {"type": "string", "enum": ["open", "in_progress", "done", "blocked"]},
                    "depends_on": {"type": "array", "items": {"type": "string"}},
                    "notes": {"type": "string"},
                    "priority": {"type": "integer", "default": 2},
                },
            },
        },
    ),
    (
        ("serena", "graphify"),
        {
            "name": "code_symbols",
            "description": "Localiza definicoes e referencias de um simbolo no projeto sem ler todos os arquivos (serena/graphify).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "root_dir": {"type": "string", "description": "Caminho raiz do projeto"},
                    "symbol": {"type": "string", "description": "Nome exato da funcao, classe ou simbolo"},
                    "limit": {"type": "integer", "default": 30},
                },
                "required": ["root_dir", "symbol"],
            },
        },
    ),
    (
        ("graphify", "serena"),
        {
            "name": "code_graph",
            "description": "Consulta o grafo de imports e dependencias entre arquivos do projeto (graphify).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "root_dir": {"type": "string", "description": "Caminho raiz do projeto"},
                    "target_file": {"type": "string", "description": "Arquivo relativo opcional para ver imports e dependentes"},
                    "limit": {"type": "integer", "default": 60},
                },
                "required": ["root_dir"],
            },
        },
    ),
    (
        ("context7",),
        {
            "name": "docs_lookup",
            "description": "Busca documentacao atualizada de uma biblioteca/framework via Context7.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "library": {"type": "string"},
                    "topic": {"type": "string", "default": ""},
                },
                "required": ["library"],
            },
        },
    ),
    (
        ("reverse-api-engineer",),
        {
            "name": "reverse_api_generate",
            "description": "Gera cliente de API tipado (Python ou TypeScript) somente para dominios na allowlist autorizada.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "domain": {"type": "string"},
                    "language": {"type": "string", "enum": ["python", "typescript"], "default": "python"},
                    "endpoints": {"type": "array", "items": {"type": "object"}},
                },
                "required": ["domain"],
            },
        },
    ),
]

ORCHESTRATOR_STATUS_TOOL = {
    "name": "module_orchestrator_status",
    "description": "Lista os modulos de IA ativados e desativados e metricas do HUD local do Antigravity CanalQb.",
    "inputSchema": {"type": "object", "properties": {}},
}


def active_tools() -> list[dict[str, Any]]:
    """Retorna as 3 ferramentas base do gateway + ferramentas dos modulos ligados pelo usuario."""
    out = list(TOOLS)
    any_module_enabled = False
    try:
        for req_ids, tool_def in MODULE_MCP_TOOLS:
            if any(modules.get_module_config(mid)["mode"] != "off" for mid in req_ids):
                any_module_enabled = True
                out.append(tool_def)
        if any_module_enabled:
            out.append(ORCHESTRATOR_STATUS_TOOL)
    except Exception:
        pass
    return out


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
        return {"jsonrpc": "2.0", "id": mid, "result": {"tools": active_tools()}}
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        if not isinstance(args, dict):
            args = {}
        try:
            return _dispatch_tool_call(mid, name, args)
        except (ValueError, TypeError, KeyError) as exc:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": "Argumentos invalidos: %s" % type(exc).__name__}}


def _as_int(value, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _dispatch_tool_call(mid, name, args):
    if name == "list_gateway_models":
        result = list_gateway_models(args)
    elif name == "ask_gateway_model":
        result = ask_gateway_model(args)
    elif name == "gateway_status":
        result = gateway_status(args)
    elif name == "module_orchestrator_status":
        result = _text_result(json.dumps(agent_tools.hud_summary(), ensure_ascii=False, indent=2))
    elif name == "compact_tool_output":
        r = agent_tools.compact_output(str(args.get("text") or ""), str(args.get("kind") or "auto"), _as_int(args.get("max_chars") or 3500))
        result = _text_result(json.dumps(r, ensure_ascii=False, indent=2), not r.get("ok"))
    elif name == "read_sandbox_output":
        r = agent_tools.read_sandbox_output(str(args.get("output_id") or ""), _as_int(args.get("offset") or 0), int(args.get("length") or 3000))
        result = _text_result(json.dumps(r, ensure_ascii=False, indent=2), not r.get("ok"))
    elif name == "memory_remember":
        r = agent_tools.memory_save(str(args.get("summary") or ""), str(args.get("project") or "default"), str(args.get("tags") or ""), str(args.get("kind") or "decision"))
        result = _text_result(json.dumps(r, ensure_ascii=False, indent=2), not r.get("ok"))
    elif name == "memory_recall":
        r = agent_tools.memory_recall(str(args.get("query") or ""), str(args.get("project") or ""), _as_int(args.get("limit") or 8))
        result = _text_result(json.dumps(r, ensure_ascii=False, indent=2), not r.get("ok"))
    elif name == "task_graph":
        r = agent_tools.task_graph_action(
            action=str(args.get("action") or "ready"),
            title=str(args.get("title") or ""),
            task_id=str(args.get("task_id") or ""),
            status=str(args.get("status") or ""),
            depends_on=args.get("depends_on") if isinstance(args.get("depends_on"), list) else None,
            notes=str(args.get("notes") or ""),
            project=str(args.get("project") or "default"),
            priority=int(args.get("priority") or 2),
        )
        result = _text_result(json.dumps(r, ensure_ascii=False, indent=2), not r.get("ok"))
    elif name == "code_symbols":
        r = agent_tools.code_search_symbols(str(args.get("root_dir") or ""), str(args.get("symbol") or ""), _as_int(args.get("limit") or 30))
        result = _text_result(json.dumps(r, ensure_ascii=False, indent=2), not r.get("ok"))
    elif name == "code_graph":
        r = agent_tools.code_graph(str(args.get("root_dir") or ""), str(args.get("target_file") or ""), _as_int(args.get("limit") or 60))
        result = _text_result(json.dumps(r, ensure_ascii=False, indent=2), not r.get("ok"))
    elif name == "docs_lookup":
        r = agent_tools.docs_lookup(str(args.get("library") or ""), str(args.get("topic") or ""))
        result = _text_result(json.dumps(r, ensure_ascii=False, indent=2), not r.get("ok"))
    elif name == "reverse_api_generate":
        r = agent_tools.reverse_api_generate(str(args.get("domain") or ""), args.get("endpoints") if isinstance(args.get("endpoints"), list) else None, str(args.get("language") or "python"))
        result = _text_result(json.dumps(r, ensure_ascii=False, indent=2), not r.get("ok"))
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
