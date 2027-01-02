"""Servidor MCP local (stdio) que expoe o gateway do Antigravity CanalQb ao Claude.

Permite que o Claude Desktop logado na conta online use os modelos do nosso
gateway dentro da conversa, sem sair da conta e sem expor credenciais.
"""
from __future__ import annotations

import json
import sys
import urllib.request
from typing import Any

from . import agent_tools, le_extensions, modules, paths, providers, proxy_manager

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
    (
        ("reverse-api-engineer",),
        {
            "name": "reverse_api_import_har",
            "description": "Importa captura HAR/HTTP de um dominio na allowlist, infere rotas/tipos e gera cliente tipado + teste unitario.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "domain": {"type": "string"},
                    "har_data": {"description": "Objeto HAR JSON ou lista de requisicoes capturadas"},
                    "language": {"type": "string", "enum": ["python", "typescript"], "default": "python"},
                },
                "required": ["domain", "har_data"],
            },
        },
    ),
    (
        ("serena",),
        {
            "name": "code_edit_symbol",
            "description": "Edita uma funcao/classe por simbolo (Serena). Sempre gera preview diff e exige confirmed=true para gravar.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "root_dir": {"type": "string"},
                    "file_path": {"type": "string"},
                    "symbol": {"type": "string"},
                    "new_code": {"type": "string"},
                    "confirmed": {"type": "boolean", "default": False},
                },
                "required": ["root_dir", "file_path", "symbol", "new_code"],
            },
        },
    ),
    (
        ("graphify", "serena"),
        {
            "name": "code_graph_index",
            "description": "Indexa codigo-fonte e documentos (.md) num grafo persistente e consulta impacto transitivo (graphify).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "root_dir": {"type": "string"},
                    "target_file": {"type": "string", "default": ""},
                },
                "required": ["root_dir"],
            },
        },
    ),
    (
        ("context7",),
        {
            "name": "docs_fetch",
            "description": "Busca e retorna trecho real da documentacao atualizada por biblioteca e versao via Context7.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "library": {"type": "string"},
                    "topic": {"type": "string", "default": ""},
                    "version": {"type": "string", "default": ""},
                },
                "required": ["library"],
            },
        },
    ),
    (
        ("chrome-devtools-mcp",),
        {
            "name": "chrome_isolated_profile",
            "description": "Prepara perfil isolado do Chrome/Edge sem contas pessoais para inspecao via Chrome DevTools MCP.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "default": ""},
                    "port": {"type": "integer", "default": 9222},
                    "launch": {"type": "boolean", "default": False},
                    "confirmed": {"type": "boolean", "default": False},
                },
            },
        },
    ),
    (
        ("spec-kit", "superpowers", "gstack"),
        {
            "name": "methodology_workflow",
            "description": "Fluxo Spec Kit / Superpowers / gstack: create_spec, create_plan (TDD), qa_review (CEO/Designer/QA) ou list.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["create_spec", "create_plan", "qa_review", "list"], "default": "list"},
                    "project": {"type": "string", "default": "default"},
                    "title": {"type": "string", "default": ""},
                    "content": {"type": "string", "default": ""},
                    "steps": {"type": "array", "items": {"type": "string"}},
                },
            },
        },
    ),
    (
        ("oh-my-claudecode", "ruflo", "wshobson-agents"),
        {
            "name": "team_orchestrate",
            "description": "Coordena papeis de equipe (Arquiteto, Implementador, Revisor, QA) sob o unico orquestrador ativo.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "objective": {"type": "string"},
                    "roles": {"type": "array", "items": {"type": "string"}},
                    "project": {"type": "string", "default": "default"},
                    "execute": {"type": "boolean", "default": False},
                },
                "required": ["objective"],
            },
        },
    ),
    (
        ("claude-hud",),
        {
            "name": "hud_daily_report",
            "description": "Relatorio diario do Claude HUD: requisicoes, custo estimado, economia de tokens antes/depois e estado dos tokens.",
            "inputSchema": {
                "type": "object",
                "properties": {"days": {"type": "integer", "default": 7}},
            },
        },
    ),
    (
        ("cc-switch",),
        {
            "name": "switch_provider_profile",
            "description": "Lista ou alterna em 1 clique o perfil de provedor/modelo padrao do gateway (CC Switch).",
            "inputSchema": {
                "type": "object",
                "properties": {"profile_id": {"type": "string", "default": ""}},
            },
        },
    ),
    (
        ("vork",),
        {
            "name": "vork_scene_plan",
            "description": "Verifica GPU/Blender e gera especificacao/script Blender revisavel para cena 3D/VFX (vork).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "prompt": {"type": "string"},
                    "output_name": {"type": "string", "default": "scene"},
                    "engine": {"type": "string", "default": "CYCLES"},
                },
                "required": ["prompt"],
            },
        },
    ),
    (
        ("freellmapi-router",),
        {
            "name": "failover_router_control",
            "description": "Consulta ou ajusta o roteador nativo cross-provider gratuito (FreeLLMAPI): status, update ou suggest.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["status", "update", "suggest"], "default": "status"},
                    "handoff_note": {"type": "boolean"},
                    "only_free": {"type": "boolean"},
                    "max_fallbacks": {"type": "integer", "default": 3},
                },
            },
        },
    ),
    (
        ("happy",),
        {
            "name": "happy_remote_session",
            "description": "Status e preparo do Happy (sessoes criptografadas no celular) sem iniciar tunel automaticamente.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["status", "prepare", "health"], "default": "status"},
                    "session_label": {"type": "string", "default": ""},
                },
            },
        },
    ),
    (
        ("agent-skills",),
        {
            "name": "agent_skills_search",
            "description": "Busca no catalogo local de skills oficiais (Agent Skills) por nome, descricao ou url.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "default": ""},
                    "limit": {"type": "integer", "default": 10},
                },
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
    if value is None or value == "":
        return default
    return int(value)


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
        r = agent_tools.compact_output(str(args.get("text") or ""), str(args.get("kind") or "auto"), _as_int(args.get("max_chars"), 3500))
        result = _text_result(json.dumps(r, ensure_ascii=False, indent=2), not r.get("ok"))
    elif name == "read_sandbox_output":
        r = agent_tools.read_sandbox_output(str(args.get("output_id") or ""), _as_int(args.get("offset"), 0), _as_int(args.get("length"), 3000))
        result = _text_result(json.dumps(r, ensure_ascii=False, indent=2), not r.get("ok"))
    elif name == "memory_remember":
        r = agent_tools.memory_save(str(args.get("summary") or ""), str(args.get("project") or "default"), str(args.get("tags") or ""), str(args.get("kind") or "decision"))
        result = _text_result(json.dumps(r, ensure_ascii=False, indent=2), not r.get("ok"))
    elif name == "memory_recall":
        r = agent_tools.memory_recall(str(args.get("query") or ""), str(args.get("project") or ""), _as_int(args.get("limit"), 8))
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
            priority=_as_int(args.get("priority"), 2),
        )
        result = _text_result(json.dumps(r, ensure_ascii=False, indent=2), not r.get("ok"))
    elif name == "code_symbols":
        r = agent_tools.code_search_symbols(str(args.get("root_dir") or ""), str(args.get("symbol") or ""), _as_int(args.get("limit"), 30))
        result = _text_result(json.dumps(r, ensure_ascii=False, indent=2), not r.get("ok"))
    elif name == "code_edit_symbol":
        r = le_extensions.code_edit_symbol(
            str(args.get("root_dir") or ""),
            str(args.get("file_path") or ""),
            str(args.get("symbol") or ""),
            str(args.get("new_code") or ""),
            confirmed=bool(args.get("confirmed", False)),
        )
        result = _text_result(json.dumps(r, ensure_ascii=False, indent=2), not r.get("ok"))
    elif name == "code_graph":
        r = agent_tools.code_graph(str(args.get("root_dir") or ""), str(args.get("target_file") or ""), _as_int(args.get("limit"), 60))
        result = _text_result(json.dumps(r, ensure_ascii=False, indent=2), not r.get("ok"))
    elif name == "code_graph_index":
        root_dir = str(args.get("root_dir") or "")
        target_file = str(args.get("target_file") or "")
        r = le_extensions.code_graph_query(root_dir, target_file) if target_file else le_extensions.code_graph_index(root_dir)
        result = _text_result(json.dumps(r, ensure_ascii=False, indent=2), not r.get("ok"))
    elif name == "docs_lookup":
        r = agent_tools.docs_lookup(str(args.get("library") or ""), str(args.get("topic") or ""))
        result = _text_result(json.dumps(r, ensure_ascii=False, indent=2), not r.get("ok"))
    elif name == "docs_fetch":
        r = le_extensions.docs_fetch_content(str(args.get("library") or ""), str(args.get("topic") or ""), str(args.get("version") or ""))
        result = _text_result(json.dumps(r, ensure_ascii=False, indent=2), not r.get("ok"))
    elif name == "chrome_isolated_profile":
        r = le_extensions.chrome_isolated_profile(
            url=str(args.get("url") or ""),
            port=_as_int(args.get("port"), 9222),
            launch=bool(args.get("launch", False)),
            confirmed=bool(args.get("confirmed", False)),
        )
        result = _text_result(json.dumps(r, ensure_ascii=False, indent=2), not r.get("ok"))
    elif name == "reverse_api_generate":
        r = agent_tools.reverse_api_generate(str(args.get("domain") or ""), args.get("endpoints") if isinstance(args.get("endpoints"), list) else None, str(args.get("language") or "python"))
        result = _text_result(json.dumps(r, ensure_ascii=False, indent=2), not r.get("ok"))
    elif name == "reverse_api_import_har":
        r = le_extensions.reverse_api_import_har(str(args.get("domain") or ""), args.get("har_data") or {}, str(args.get("language") or "python"))
        result = _text_result(json.dumps(r, ensure_ascii=False, indent=2), not r.get("ok"))
    elif name == "methodology_workflow":
        r = le_extensions.methodology_workflow(
            action=str(args.get("action") or "list"),
            project=str(args.get("project") or "default"),
            title=str(args.get("title") or ""),
            content=str(args.get("content") or ""),
            steps=args.get("steps") if isinstance(args.get("steps"), list) else None,
        )
        result = _text_result(json.dumps(r, ensure_ascii=False, indent=2), not r.get("ok"))
    elif name == "team_orchestrate":
        r = le_extensions.team_orchestrate(
            objective=str(args.get("objective") or ""),
            roles=args.get("roles") if isinstance(args.get("roles"), list) else None,
            project=str(args.get("project") or "default"),
            execute=bool(args.get("execute", False)),
        )
        result = _text_result(json.dumps(r, ensure_ascii=False, indent=2), not r.get("ok"))
    elif name == "hud_daily_report":
        r = le_extensions.hud_daily_report(days=_as_int(args.get("days"), 7))
        result = _text_result(json.dumps(r, ensure_ascii=False, indent=2), not r.get("ok"))
    elif name == "switch_provider_profile":
        pid = str(args.get("profile_id") or "").strip()
        r = le_extensions.switch_provider_profile(pid) if pid else le_extensions.list_provider_profiles()
        result = _text_result(json.dumps(r, ensure_ascii=False, indent=2), not r.get("ok"))
    elif name == "vork_scene_plan":
        r = le_extensions.vork_scene_plan(str(args.get("prompt") or ""), str(args.get("output_name") or "scene"), str(args.get("engine") or "CYCLES"))
        result = _text_result(json.dumps(r, ensure_ascii=False, indent=2), not r.get("ok"))
    elif name == "failover_router_control":
        r = le_extensions.failover_router_control(
            action=str(args.get("action") or "status"),
            handoff_note=args.get("handoff_note") if isinstance(args.get("handoff_note"), bool) else None,
            only_free=args.get("only_free") if isinstance(args.get("only_free"), bool) else None,
            max_fallbacks=_as_int(args.get("max_fallbacks"), 0) or None,
        )
        result = _text_result(json.dumps(r, ensure_ascii=False, indent=2), not r.get("ok"))
    elif name == "happy_remote_session":
        r = le_extensions.happy_remote_session(
            action=str(args.get("action") or "status"),
            session_label=str(args.get("session_label") or ""),
        )
        result = _text_result(json.dumps(r, ensure_ascii=False, indent=2), not r.get("ok"))
    elif name == "agent_skills_search":
        r = le_extensions.agent_skills_search(
            query=str(args.get("query") or ""),
            limit=_as_int(args.get("limit"), 10),
        )
        result = _text_result(json.dumps(r, ensure_ascii=False, indent=2), not r.get("ok"))
    else:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "Ferramenta desconhecida"}}
    return {"jsonrpc": "2.0", "id": mid, "result": result}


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
            # Protocolo MCP stdio usa JSON delimitado por linha (JSONL); o
            # enquadramento Content-Length (estilo LSP) nao e reconhecido por
            # clientes como OpenCode/Claude e causa "Request timed out".
            data = json.dumps(reply, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            sys.stdout.buffer.write(data.replace(b"\n", b"\\n").replace(b"\r", b"\\r") + b"\n")
            sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
