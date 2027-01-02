"""Orquestrador local de modulos de IA (DESATIVADO | ATIVADO).

Implementa a Fase 1 do plano de expansao:
- Registro persistente em <data_dir>/modules.json (padrao inicial da instalacao: todos 'on').
- Catalogo dos 21 modulos organizados em 7 categorias com licenca e avisos de seguranca.
- Healthcheck nao-bloqueante para verificar dependencias/CLIs instalados no computador.
- Regra de orquestrador unico de equipe (apenas 1 ativo entre oh-my-claudecode, ruflo, wshobson-agents).
- Confirmacao obrigatoria para acoes de risco (instalar, apagar/purge) + botao Parar + logs isolados.
- Configuracao nativa do roteador cross-provider gratuito com nota opcional de transferencia de contexto.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

from . import db, paths, security

VALID_MODES = ("off", "on")
DEFAULT_MODE = "on"
_ON_ALIASES = {"on", "manual", "auto", "ativado", "1", "true", "yes", "sim"}
_OFF_ALIASES = {"off", "desativado", "0", "false", "no", "nao"}
TEAM_ORCHESTRATOR_GROUP = "team_orchestrator"


def _normalize_mode(raw: Any) -> str:
    """Aceita estados antigos (manual/auto) como ATIVADO e mantem apenas on|off."""
    s = str(raw if raw is not None else DEFAULT_MODE).strip().lower()
    if s in _OFF_ALIASES:
        return "off"
    if s in _ON_ALIASES or not s:
        return "on"
    raise ValueError("Modo invalido: use on (ativado) ou off (desativado)")

_STATE_LOCK = threading.RLock()
_RUNNING_LOCK = threading.RLock()
_RUNNING_PROCS: dict[str, dict[str, Any]] = {}


def _now_iso() -> str:
    return db.now_iso()


def _tokens_conn():
    c = db.connect()
    c.execute(
        """CREATE TABLE IF NOT EXISTS module_tokens (
           id TEXT PRIMARY KEY,
           module_id TEXT NOT NULL,
           env_name TEXT NOT NULL,
           secret TEXT NOT NULL,
           mask TEXT NOT NULL,
           created_at TEXT NOT NULL,
           updated_at TEXT NOT NULL,
           UNIQUE(module_id, env_name)
        )"""
    )
    return c


def save_module_token(module_id: str, env_name: str, value: str) -> dict[str, Any]:
    """Guarda um token de modulo no cofre local (DPAPI/chave local), nunca em texto puro."""
    if module_id not in _CATALOG_BY_ID:
        raise KeyError("Modulo desconhecido: %s" % module_id)
    name = str(env_name or "").strip().upper()
    if not re.match(r"^[A-Z][A-Z0-9_]{1,63}$", name):
        return {"ok": False, "error": "invalid_env_name", "message": "Nome de variavel de ambiente invalido."}
    plain = str(value or "").strip()
    if not plain:
        return {"ok": False, "error": "empty_token", "message": "Informe o token."}
    protected = security.protect(plain)
    mask = security.mask_secret(plain)
    ts = _now_iso()
    c = _tokens_conn()
    try:
        row = c.execute("SELECT id FROM module_tokens WHERE module_id=? AND env_name=?", (module_id, name)).fetchone()
        tid = row["id"] if row else db.new_id("mtk")
        if row:
            c.execute(
                "UPDATE module_tokens SET secret=?, mask=?, updated_at=? WHERE id=?",
                (protected, mask, ts, tid),
            )
        else:
            c.execute(
                "INSERT INTO module_tokens(id, module_id, env_name, secret, mask, created_at, updated_at) VALUES(?,?,?,?,?,?,?)",
                (tid, module_id, name, protected, mask, ts, ts),
            )
        c.commit()
    finally:
        c.close()
    append_module_log(module_id, "INFO", "Token de ambiente %s cadastrado (%s)." % (name, mask))
    return {"ok": True, "id": tid, "module_id": module_id, "env_name": name, "mask": mask}


def list_module_tokens() -> list[dict[str, Any]]:
    c = _tokens_conn()
    try:
        rows = c.execute("SELECT id, module_id, env_name, mask, updated_at FROM module_tokens ORDER BY module_id, env_name").fetchall()
        return [dict(r) for r in rows]
    finally:
        c.close()


def delete_module_token(token_id: str) -> dict[str, Any]:
    c = _tokens_conn()
    try:
        cur = c.execute("DELETE FROM module_tokens WHERE id=?", (str(token_id or ""),))
        c.commit()
        return {"ok": True, "deleted": int(cur.rowcount)}
    finally:
        c.close()


def module_token_env(module_id: str) -> dict[str, str]:
    c = _tokens_conn()
    try:
        rows = c.execute("SELECT env_name, secret FROM module_tokens WHERE module_id=?", (module_id,)).fetchall()
    finally:
        c.close()
    out: dict[str, str] = {}
    for r in rows:
        try:
            plain = security.unprotect(r["secret"]).strip()
            if plain:
                out[str(r["env_name"])] = plain
        except Exception:
            continue
    return out


def modules_config_path() -> Path:
    return paths.data_dir() / "modules.json"


def module_logs_dir() -> Path:
    d = paths.logs_dir() / "modules"
    d.mkdir(parents=True, exist_ok=True)
    return d


def module_log_path(module_id: str) -> Path:
    safe = re.sub(r"[^a-z0-9_-]+", "_", str(module_id or "").lower()).strip("_") or "unknown"
    return module_logs_dir() / ("%s.log" % safe)


def append_module_log(module_id: str, level: str, message: str) -> None:
    lvl = str(level or "INFO").upper()[:5]
    clean_msg = str(message or "").rstrip()
    line = "%s | %-5s | %s\n" % (_now_iso(), lvl, clean_msg)
    try:
        p = module_log_path(module_id)
        with p.open("a", encoding="utf-8") as f:
            f.write(line)
    except OSError:
        pass
    if lvl in ("WARN", "WARNI", "ERROR", "ERR"):
        try:
            from . import monitor
            monitor.record_event(
                kind="script",
                severity="error" if lvl.startswith("ERR") else "warn",
                agent="Módulo %s" % module_id,
                message=clean_msg[:500],
            )
        except Exception:
            pass


def read_module_logs(module_id: str, limit: int = 120) -> list[str]:
    p = module_log_path(module_id)
    if not p.exists():
        return []
    try:
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
        return lines[-max(1, min(int(limit), 500)):]
    except OSError:
        return []


def clear_module_logs(module_id: str) -> bool:
    p = module_log_path(module_id)
    try:
        if p.exists():
            p.unlink()
        return True
    except OSError:
        return False


# ---------------------------------------------------------------------------
# Catalogo oficial dos 21 modulos (alinhado a le.txt)
# ---------------------------------------------------------------------------
MODULE_CATALOG: list[dict[str, Any]] = [
    # ---- Roteamento e midia (inclui roteador nativo integrado ao gateway) ----
    {
        "id": "freellmapi-router",
        "name": "Failover Cross-Provider Gratuito (FreeLLMAPI)",
        "category": "Roteamento e mídia",
        "phase": 7,
        "scope": "product",
        "native": True,
        "license": "MIT",
        "license_warning": "Uso pessoal/experimental conforme termos de cada provedor gratuito. Mantido 100% em 127.0.0.1.",
        "description": "Quando todos os tokens de um fornecedor atingem cota/rate-limit no gateway /v1 ou /v1/messages, salta automaticamente para outro modelo gratuito de outro fornecedor com token ativo e pode enviar uma nota breve de transferência de contexto.",
        "suggested_mode": "on",
        "default_trigger": "cota/rate-limit (429/402/403/503) em chamada do gateway /v1 ou /v1/messages",
        "trigger_keywords": ["429", "quota", "rate_limit", "failover", "cota"],
        "requires_confirmation": False,
        "repo_url": "https://github.com/tashfeenahmed/freellmapi",
        "install_hint": "Integrado nativamente ao gateway local do Antigravity CanalQb — basta manter o módulo ativado.",
        "check_commands": [],
        "default_options": {"handoff_note": True, "max_fallbacks": 3, "only_free": True},
    },
    # ---- Contexto e tokens ----
    {
        "id": "rtk",
        "name": "rtk (Compactador de saída)",
        "category": "Contexto e tokens",
        "phase": 2,
        "scope": "product",
        "native": False,
        "license": "Apache-2.0 (edição oss) / BUSL-1.1",
        "license_warning": "A edição padrão inclui motor BUSL-1.1; prefira a edição oss (Apache-2.0). Meça a economia real de tokens.",
        "description": "Compacta a saída de comandos de desenvolvimento antes do agente ler, reduzindo o consumo de contexto/tokens.",
        "suggested_mode": "on",
        "default_trigger": "saída longa de comando de build, teste ou git",
        "trigger_keywords": ["test", "build", "git", "npm", "pytest", "log"],
        "requires_confirmation": True,
        "repo_url": "https://github.com/rtk-ai/rtk",
        "install_hint": "Consulte o README oficial para instalar a edição oss (Apache-2.0) e verificar com `rtk --version`.",
        "check_commands": ["rtk"],
        "run_commands": {"check": ["rtk", "--version"]},
    },
    {
        "id": "claude-mem",
        "name": "claude-mem (Memória entre sessões)",
        "category": "Contexto e tokens",
        "phase": 2,
        "scope": "product",
        "native": False,
        "license": "Apache-2.0",
        "license_warning": "Estatística de uso vem ligada por padrão; revise a privacidade antes de usar com dados de terceiros. Requer Node 20.19+/22.12+.",
        "description": "Carrega contexto relevante de sessões anteriores automaticamente para a próxima sessão do agente.",
        "suggested_mode": "on",
        "default_trigger": "início de nova sessão de trabalho no projeto",
        "trigger_keywords": ["sessao", "memoria", "historico", "continuar"],
        "requires_confirmation": True,
        "repo_url": "https://github.com/thedotmack/claude-mem",
        "install_hint": "npx claude-mem install",
        "check_commands": ["claude-mem", "npx"],
        "run_commands": {"install": ["npx", "--yes", "claude-mem", "install"]},
    },
    {
        "id": "beads",
        "name": "beads (Grafo de tarefas entre sessões)",
        "category": "Contexto e tokens",
        "phase": 2,
        "scope": "product",
        "native": False,
        "license": "MIT",
        "license_warning": "",
        "description": "Mantém tarefas longas organizadas como um grafo de dependências persistente entre sessões.",
        "suggested_mode": "on",
        "default_trigger": "tarefas longas com múltiplas etapas e dependências",
        "trigger_keywords": ["tarefa", "dependencia", "roadmap", "epic", "beads"],
        "requires_confirmation": True,
        "repo_url": "https://github.com/gastownhall/beads",
        "install_hint": "npm install -g @beads/bd",
        "check_commands": ["bd"],
        "run_commands": {
            "install": ["npm", "install", "-g", "@beads/bd"],
            "check": ["bd", "--version"],
        },
    },
    {
        "id": "context-mode",
        "name": "context-mode (Sandbox local de contexto)",
        "category": "Contexto e tokens",
        "phase": 2,
        "scope": "product",
        "native": False,
        "license": "Elastic License 2.0",
        "license_warning": "Elastic License 2.0: uso estritamente local; não pode ser oferecido a terceiros como serviço hospedado.",
        "description": "Mantém saídas grandes de ferramentas fora do contexto principal do agente via sandbox local.",
        "suggested_mode": "on",
        "default_trigger": "ferramenta retorna saída extensa acima do limite de contexto",
        "trigger_keywords": ["sandbox", "contexto", "grande", "output"],
        "requires_confirmation": True,
        "repo_url": "https://github.com/mksglu/context-mode",
        "install_hint": "claude plugin marketplace add mksglu/context-mode && claude plugin install context-mode@context-mode",
        "check_commands": ["claude"],
    },
    # ---- Entender o codigo ----
    {
        "id": "graphify",
        "name": "Graphify (Grafo consultável do código)",
        "category": "Entender o código",
        "phase": 3,
        "scope": "product",
        "native": False,
        "license": "Apache-2.0",
        "license_warning": "Atenção ao nome do pacote PyPI com dois 'y': graphifyy.",
        "description": "Transforma código-fonte e documentos em um grafo consultável para responder onde funções e módulos são usados sem ler todo o repositório.",
        "suggested_mode": "on",
        "default_trigger": "consulta estrutural sobre arquitetura ou impacto de alteração",
        "trigger_keywords": ["grafo", "arquitetura", "impacto", "dependencias", "graphify"],
        "requires_confirmation": True,
        "repo_url": "https://github.com/Graphify-Labs/graphify",
        "install_hint": "uv tool install graphifyy && graphify install",
        "check_commands": ["graphify", "uv"],
        "run_commands": {
            "install": ["uv", "tool", "install", "graphifyy"],
            "check": ["graphify", "--help"],
        },
    },
    {
        "id": "serena",
        "name": "Serena (Navegação e edição por símbolo)",
        "category": "Entender o código",
        "phase": 3,
        "scope": "product",
        "native": False,
        "license": "GPL-3.0-or-later (SolidLSP: MIT)",
        "license_warning": "Aplicação sob GPL-3.0-or-later (SolidLSP é MIT). O autor recomenda instalar via uv e evitar marketplace.",
        "description": "Localiza referências, definições e edita código por símbolo sem precisar abrir arquivos inteiros.",
        "suggested_mode": "on",
        "default_trigger": "busca de símbolo, referência ou refatoração cirúrgica",
        "trigger_keywords": ["simbolo", "referencia", "refatorar", "funcao", "classe", "serena"],
        "requires_confirmation": True,
        "repo_url": "https://github.com/oraios/serena",
        "install_hint": "uv tool install -p 3.13 serena-agent",
        "check_commands": ["serena-agent", "uv"],
        "run_commands": {
            "install": ["uv", "tool", "install", "-p", "3.13", "serena-agent"],
            "check": ["serena-agent", "--help"],
        },
    },
    {
        "id": "context7",
        "name": "Context7 (Documentação atualizada por versão)",
        "category": "Entender o código",
        "phase": 3,
        "scope": "product",
        "native": False,
        "license": "MIT",
        "license_warning": "",
        "description": "Busca documentação atualizada e específica da versão de bibliotecas e frameworks via MCP.",
        "suggested_mode": "on",
        "default_trigger": "pedido cita biblioteca, SDK ou versão específica",
        "trigger_keywords": ["docs", "documentacao", "biblioteca", "sdk", "versao", "context7"],
        "requires_confirmation": True,
        "repo_url": "https://github.com/upstash/context7",
        "install_hint": "npx ctx7 setup",
        "check_commands": ["ctx7", "npx"],
        "run_commands": {"install": ["npx", "--yes", "ctx7", "setup"]},
    },
    {
        "id": "chrome-devtools-mcp",
        "name": "Chrome DevTools MCP",
        "category": "Entender o código",
        "phase": 3,
        "scope": "product",
        "native": False,
        "license": "BSD-3-Clause",
        "license_warning": "Use sempre um perfil de navegador separado sem contas pessoais logadas.",
        "description": "Permite ao agente inspecionar um Chrome ao vivo: console, rede, DOM e desempenho.",
        "suggested_mode": "on",
        "default_trigger": "inspeção manual de página web, rede ou console do navegador",
        "trigger_keywords": ["chrome", "devtools", "console", "rede", "dom", "lcp"],
        "requires_confirmation": True,
        "repo_url": "https://github.com/ChromeDevTools/chrome-devtools-mcp",
        "install_hint": "/plugin marketplace add ChromeDevTools/chrome-devtools-mcp && /plugin install chrome-devtools-mcp@chrome-devtools-plugins",
        "check_commands": ["npx"],
    },
    # ---- Automacao de APIs ----
    {
        "id": "reverse-api-engineer",
        "name": "reverse-api-engineer (Engenharia reversa de APIs)",
        "category": "Automação de APIs",
        "phase": 4,
        "scope": "product",
        "native": False,
        "license": "MIT",
        "license_warning": "Use apenas em sites seus ou com autorização explícita. Limpe gravações com o comando purge após uso.",
        "description": "Converte tráfego HTTP capturado de um domínio autorizado em um cliente de API tipado pronto para testes.",
        "suggested_mode": "on",
        "default_trigger": "domínio está na lista de domínios autorizados",
        "trigger_keywords": ["reverse-api", "captura", "cliente de api", "har"],
        "requires_confirmation": True,
        "supports_purge": True,
        "repo_url": "https://github.com/kalil0321/reverse-api-engineer",
        "install_hint": "uv tool install reverse-api-engineer",
        "check_commands": ["reverse-api-engineer", "uv"],
        "run_commands": {
            "install": ["uv", "tool", "install", "reverse-api-engineer"],
            "check": ["reverse-api-engineer", "--help"],
            "purge": ["reverse-api-engineer", "purge"],
        },
        "default_options": {"allowed_domains": []},
    },
    # ---- Metodologia ----
    {
        "id": "superpowers",
        "name": "Superpowers (Idear, planejar e TDD)",
        "category": "Metodologia",
        "phase": 5,
        "scope": "dev",
        "native": False,
        "license": "MIT",
        "license_warning": "Ferramenta de desenvolvimento: ajuda a construir projetos com brainstorm, plano e testes primeiro.",
        "description": "Conjunto de habilidades estruturadas para ideação, planejamento detalhado e desenvolvimento guiado por testes (TDD).",
        "suggested_mode": "on",
        "default_trigger": "início de nova funcionalidade complexa ou refatoração",
        "trigger_keywords": ["plano", "brainstorm", "tdd", "superpowers"],
        "requires_confirmation": True,
        "repo_url": "https://github.com/obra/superpowers",
        "install_hint": "agy plugin install https://github.com/obra/superpowers",
        "check_commands": ["agy", "claude"],
    },
    {
        "id": "spec-kit",
        "name": "Spec Kit (Especificação → Plano → Código)",
        "category": "Metodologia",
        "phase": 5,
        "scope": "dev",
        "native": False,
        "license": "MIT",
        "license_warning": "Ferramenta de desenvolvimento orientada a especificações.",
        "description": "Formaliza a especificação técnica antes de planejar e implementar cada entrega.",
        "suggested_mode": "on",
        "default_trigger": "criação de especificação formal antes de codificar",
        "trigger_keywords": ["spec", "especificacao", "specify"],
        "requires_confirmation": True,
        "repo_url": "https://github.com/github/spec-kit",
        "install_hint": "uv tool install specify-cli",
        "check_commands": ["specify", "uv"],
        "run_commands": {
            "install": ["uv", "tool", "install", "specify-cli"],
            "check": ["specify", "--help"],
        },
    },
    {
        "id": "gstack",
        "name": "gstack (CEO, Designer e QA)",
        "category": "Metodologia",
        "phase": 5,
        "scope": "dev",
        "native": False,
        "license": "MIT",
        "license_warning": "",
        "description": "Comandos especializados de revisão, QA e entrega como /review e /office-hours.",
        "suggested_mode": "on",
        "default_trigger": "revisão de produto, design ou QA antes de entrega",
        "trigger_keywords": ["review", "qa", "gstack", "office-hours"],
        "requires_confirmation": True,
        "repo_url": "https://github.com/garrytan/gstack",
        "install_hint": "Solicite ao agente: Install gstack from https://github.com/garrytan/gstack",
        "check_commands": ["claude"],
    },
    {
        "id": "agent-skills",
        "name": "Agent Skills (Skills oficiais Anthropic)",
        "category": "Metodologia",
        "phase": 5,
        "scope": "product",
        "native": False,
        "license": "Varia por pasta (maioria Apache-2.0)",
        "license_warning": "Verifique a licença individual de cada pasta/skill antes de redistribuir.",
        "description": "Coleção oficial de habilidades reutilizáveis (Anthropic Skills e templates aitmpl.com / github-official MCP) para documentos, design, testes web e MCP.",
        "suggested_mode": "on",
        "default_trigger": "tarefa corresponde a uma skill oficial disponível",
        "trigger_keywords": ["skill", "documento", "design", "mcp"],
        "requires_confirmation": True,
        "repo_url": "https://github.com/anthropics/skills",
        "install_hint": "/plugin marketplace add anthropics/skills && /plugin install example-skills@anthropic-agent-skills",
        "check_commands": ["claude"],
    },
    # ---- Equipe de agentes (exclusivos entre si: apenas 1 ativo por vez) ----
    {
        "id": "oh-my-claudecode",
        "name": "oh-my-claudecode (Equipe de agentes)",
        "category": "Equipe de agentes",
        "phase": 5,
        "scope": "product",
        "native": False,
        "exclusive_group": TEAM_ORCHESTRATOR_GROUP,
        "license": "MIT",
        "license_warning": "Alto consumo de tokens. Apenas UM orquestrador de equipe pode ficar ativo por vez.",
        "description": "Coordena múltiplos agentes especializados trabalhando em equipe dentro do Claude Code.",
        "suggested_mode": "on",
        "default_trigger": "acionamento manual para projetos grandes multi-etapas",
        "trigger_keywords": ["equipe", "multiagente", "oh-my-claudecode"],
        "requires_confirmation": True,
        "repo_url": "https://github.com/Yeachan-Heo/oh-my-claudecode",
        "install_hint": "/plugin marketplace add https://github.com/Yeachan-Heo/oh-my-claudecode && /plugin install oh-my-claudecode",
        "check_commands": ["claude"],
    },
    {
        "id": "ruflo",
        "name": "ruflo (Esquadrões paralelos + memória)",
        "category": "Equipe de agentes",
        "phase": 5,
        "scope": "product",
        "native": False,
        "exclusive_group": TEAM_ORCHESTRATOR_GROUP,
        "license": "MIT",
        "license_warning": "O init adiciona agentes, hooks e MCP ao projeto — teste primeiro numa cópia. Apenas UM orquestrador de equipe por vez.",
        "description": "Executa esquadrões paralelos de agentes com memória compartilhada e suporte a MCP.",
        "suggested_mode": "on",
        "default_trigger": "acionamento manual para execução paralela em esquadrões",
        "trigger_keywords": ["esquadrao", "paralelo", "ruflo"],
        "requires_confirmation": True,
        "repo_url": "https://github.com/ruvnet/ruflo",
        "install_hint": "npx ruflo@3.0.0 init (versão fixada; teste primeiro numa cópia do projeto)",
        "check_commands": ["npx"],
    },
    {
        "id": "wshobson-agents",
        "name": "wshobson/agents (Plugins e workflows)",
        "category": "Equipe de agentes",
        "phase": 5,
        "scope": "product",
        "native": False,
        "exclusive_group": TEAM_ORCHESTRATOR_GROUP,
        "license": "MIT",
        "license_warning": "Instale apenas os plugins necessários. Apenas UM orquestrador de equipe pode ficar ativo por vez.",
        "description": "Biblioteca modular de agentes prontos, workflows e skills no padrão Claude Code.",
        "suggested_mode": "on",
        "default_trigger": "acionamento manual conforme stack do projeto",
        "trigger_keywords": ["workflow", "wshobson", "agentes"],
        "requires_confirmation": True,
        "repo_url": "https://github.com/wshobson/agents",
        "install_hint": "/plugin marketplace add wshobson/agents && /plugin install python-development@claude-code-workflows",
        "check_commands": ["claude"],
    },
    # ---- Controle ----
    {
        "id": "happy",
        "name": "Happy (Sessões criptografadas no celular)",
        "category": "Controle",
        "phase": 6,
        "scope": "product",
        "native": False,
        "license": "MIT",
        "license_warning": "Acesso remoto criptografado ponta a ponta — ative apenas manualmente quando precisar acompanhar pelo celular.",
        "description": "Permite acompanhar e controlar sessões locais do agente pelo celular com criptografia ponta a ponta.",
        "suggested_mode": "on",
        "default_trigger": "acionamento manual para acompanhamento remoto no celular",
        "trigger_keywords": ["celular", "mobile", "remoto", "happy"],
        "requires_confirmation": True,
        "repo_url": "https://github.com/slopus/happy",
        "install_hint": "npm install -g happy",
        "check_commands": ["happy"],
        "run_commands": {
            "install": ["npm", "install", "-g", "happy"],
            "check": ["happy", "--version"],
        },
    },
    {
        "id": "cc-switch",
        "name": "CC Switch (Troca externa de provedor/MCP)",
        "category": "Controle",
        "phase": 6,
        "scope": "product",
        "native": False,
        "license": "MIT",
        "license_warning": "O Antigravity CanalQb já gerencia provedores, MCPs e skills nativamente; use o CC Switch apenas como ferramenta externa complementar.",
        "description": "Aplicativo desktop auxiliar para alternar provedores e perfis de MCP/skills.",
        "suggested_mode": "on",
        "default_trigger": "uso manual externo quando desejado",
        "trigger_keywords": ["cc-switch", "provedor", "perfil"],
        "requires_confirmation": False,
        "repo_url": "https://github.com/farion1231/cc-switch",
        "install_hint": "Download oficial em https://ccswitch.io",
        "check_commands": [],
    },
    {
        "id": "claude-hud",
        "name": "Claude HUD (Barra de status e consumo)",
        "category": "Controle",
        "phase": 6,
        "scope": "dev",
        "native": False,
        "license": "MIT",
        "license_warning": "Requer Node 22.18+.",
        "description": "Exibe barra de status em tempo real com uso de contexto, limites, ferramentas, agentes e tarefas.",
        "suggested_mode": "on",
        "default_trigger": "monitoramento de sessão de desenvolvimento",
        "trigger_keywords": ["hud", "custo", "limites", "status"],
        "requires_confirmation": True,
        "repo_url": "https://github.com/jarrodwatts/claude-hud",
        "install_hint": "/plugin marketplace add jarrodwatts/claude-hud && /plugin install claude-hud",
        "check_commands": ["claude", "node"],
    },
    # ---- Midia 3D/VFX ----
    {
        "id": "vork",
        "name": "vork (Motor 3D, VFX e motion graphics)",
        "category": "Roteamento e mídia",
        "phase": 7,
        "scope": "product",
        "native": False,
        "license": "MIT / Apache-2.0",
        "license_warning": "Motor de 3D/VFX (não é gerenciador de agentes). Exige GPU compatível. Revise o script oficial antes de executar.",
        "description": "Motor de 3D, efeitos visuais e motion graphics comandado por agentes (com integração opcional ao Blender).",
        "suggested_mode": "on",
        "default_trigger": "pedido explícito de renderização 3D, VFX ou animação",
        "trigger_keywords": ["3d", "vfx", "blender", "motion", "render", "vork"],
        "requires_confirmation": True,
        "repo_url": "https://github.com/voyager-so/vork",
        "install_hint": "Revise https://vork.world/install.ps1 antes de executar no PowerShell.",
        "check_commands": ["vork"],
        "run_commands": {"check": ["vork", "--version"]},
    },
]

_CATALOG_BY_ID: dict[str, dict[str, Any]] = {m["id"]: m for m in MODULE_CATALOG}

# ---------------------------------------------------------------------------
# Planos de instalacao verificados para os 21 modulos (fontes oficiais)
# ---------------------------------------------------------------------------
_CLAUDE_PLUGIN_HELP = "Requer Claude Code CLI (claude) instalado; baixa o plugin pelo marketplace oficial."

_MODULE_INSTALL_PLANS: dict[str, list[dict[str, Any]]] = {
    "freellmapi-router": [
        {"kind": "native", "description": "Integrado nativamente ao gateway local (/v1 e /v1/messages); nao requer download."},
    ],
    "rtk": [
        {
            "kind": "release",
            "url": "https://github.com/rtk-ai/rtk/releases/download/v1.4.0/rtk-oss-x86_64-pc-windows-msvc.zip",
            "binaries": ["rtk.exe"],
            "description": "Baixa e extrai o binario rtk (edicao oss, Apache-2.0) para a pasta de dados do usuario.",
        },
    ],
    "claude-mem": [
        {"kind": "npm", "package": "claude-mem", "description": "Instala o CLI claude-mem via npm global no prefixo do usuario."},
    ],
    "beads": [
        {"kind": "npm", "package": "@beads/bd", "description": "Instala o CLI bd (beads) via npm global no prefixo do usuario."},
    ],
    "context-mode": [
        {"kind": "npm", "package": "context-mode", "description": "Instala o CLI context-mode via npm global no prefixo do usuario."},
    ],
    "graphify": [
        {"kind": "uv", "package": "graphifyy", "description": "Instala o pacote graphifyy (com dois 'y') via uv tool."},
    ],
    "serena": [
        {"kind": "uv", "package": "serena-agent", "python": "3.13", "description": "Instala serena-agent em Python 3.13 via uv tool."},
    ],
    "context7": [
        {"kind": "npm", "package": "ctx7", "description": "Instala o CLI ctx7 (Context7) via npm global no prefixo do usuario."},
    ],
    "chrome-devtools-mcp": [
        {"kind": "npm", "package": "chrome-devtools-mcp", "description": "Instala o servidor Chrome DevTools MCP via npm global no prefixo do usuario."},
    ],
    "reverse-api-engineer": [
        {"kind": "uv", "package": "reverse-api-engineer", "description": "Instala reverse-api-engineer via uv tool."},
    ],
    "superpowers": [
        {
            "kind": "claude_plugin",
            "plugin": "superpowers",
            "marketplace": "obra/superpowers",
            "description": "Instala o plugin superpowers no Claude Code (" + _CLAUDE_PLUGIN_HELP + ")",
        },
    ],
    "spec-kit": [
        {"kind": "uv", "package": "specify-cli", "description": "Instala o CLI specify (Spec Kit) via uv tool."},
    ],
    "gstack": [
        {
            "kind": "claude_plugin",
            "plugin": "gstack",
            "marketplace": "garrytan/gstack",
            "description": "Instala o plugin gstack no Claude Code (" + _CLAUDE_PLUGIN_HELP + ")",
        },
    ],
    "agent-skills": [
        {
            "kind": "claude_plugin",
            "plugin": "example-skills",
            "marketplace": "anthropics/skills",
            "description": "Instala o plugin example-skills (Anthropic Skills) no Claude Code (" + _CLAUDE_PLUGIN_HELP + ")",
        },
    ],
    "oh-my-claudecode": [
        {
            "kind": "claude_plugin",
            "plugin": "oh-my-claudecode",
            "marketplace": "Yeachan-Heo/oh-my-claudecode",
            "description": "Instala o plugin oh-my-claudecode no Claude Code (" + _CLAUDE_PLUGIN_HELP + ")",
        },
    ],
    "ruflo": [
        {"kind": "npm", "package": "ruflo", "description": "Instala o CLI ruflo via npm global no prefixo do usuario."},
    ],
    "wshobson-agents": [
        {
            "kind": "claude_plugin",
            "plugin": "python-development",
            "marketplace": "wshobson/agents",
            "description": "Instala o plugin python-development do marketplace wshobson/agents no Claude Code (" + _CLAUDE_PLUGIN_HELP + ")",
        },
    ],
    "happy": [
        {"kind": "npm", "package": "happy", "description": "Instala o CLI happy via npm global no prefixo do usuario."},
    ],
    "cc-switch": [
        {
            "kind": "release",
            "url": "https://github.com/farion1231/cc-switch/releases/download/v4.0.67/CC-Switch-v4.0.67-Windows-Portable.zip",
            "binaries": ["cc-switch.exe"],
            "description": "Baixa e extrai o CC Switch portatil para a pasta de dados do usuario.",
        },
    ],
    "claude-hud": [
        {
            "kind": "claude_plugin",
            "plugin": "claude-hud",
            "marketplace": "jarrodwatts/claude-hud",
            "description": "Instala o plugin claude-hud no Claude Code (" + _CLAUDE_PLUGIN_HELP + ")",
        },
    ],
    "vork": [
        {"kind": "npm", "package": "@voyager-so/vork", "description": "Instala o CLI vork via npm global no prefixo do usuario."},
    ],
}

_INSTALL_HINT_OVERRIDES: dict[str, str] = {
    "freellmapi-router": "Integrado nativamente ao gateway local do Antigravity CanalQb — basta manter o módulo ativado.",
    "rtk": "Instalador automático baixa o binário rtk (edição oss) e valida com `rtk --version`.",
    "claude-mem": "npm install -g claude-mem",
    "beads": "npm install -g @beads/bd",
    "context-mode": "npm install -g context-mode",
    "graphify": "uv tool install graphifyy",
    "serena": "uv tool install -p 3.13 serena-agent",
    "context7": "npm install -g ctx7",
    "chrome-devtools-mcp": "npm install -g chrome-devtools-mcp",
    "reverse-api-engineer": "uv tool install reverse-api-engineer",
    "superpowers": "claude plugin install superpowers --marketplace obra/superpowers -y",
    "spec-kit": "uv tool install specify-cli",
    "gstack": "claude plugin install gstack --marketplace garrytan/gstack -y",
    "agent-skills": "claude plugin install example-skills --marketplace anthropics/skills -y",
    "oh-my-claudecode": "claude plugin install oh-my-claudecode --marketplace Yeachan-Heo/oh-my-claudecode -y",
    "ruflo": "npm install -g ruflo",
    "wshobson-agents": "claude plugin install python-development --marketplace wshobson/agents -y",
    "happy": "npm install -g happy",
    "cc-switch": "Instalador automático baixa o CC Switch portátil (v4.0.67) para a pasta de dados do usuário.",
    "claude-hud": "claude plugin install claude-hud --marketplace jarrodwatts/claude-hud -y",
    "vork": "npm install -g @voyager-so/vork",
}

_CHECK_COMMANDS_OVERRIDES: dict[str, list[str]] = {
    "rtk": ["rtk"],
    "claude-mem": ["claude-mem"],
    "beads": ["bd"],
    "context-mode": ["context-mode", "claude"],
    "graphify": ["graphify", "uv"],
    "serena": ["serena-agent", "uv"],
    "context7": ["ctx7", "npx"],
    "chrome-devtools-mcp": ["chrome-devtools-mcp", "npx"],
    "reverse-api-engineer": ["reverse-api-engineer", "uv"],
    "superpowers": ["claude"],
    "spec-kit": ["specify", "uv"],
    "gstack": ["claude"],
    "agent-skills": ["claude"],
    "oh-my-claudecode": ["claude"],
    "ruflo": ["ruflo", "npx"],
    "wshobson-agents": ["claude"],
    "happy": ["happy"],
    "cc-switch": ["cc-switch"],
    "claude-hud": ["claude", "node"],
    "vork": ["vork"],
}


def _apply_catalog_install_metadata() -> None:
    """Anexa requisitos, plano, dica e comandos de verificacao a cada modulo do catalogo."""
    for spec in MODULE_CATALOG:
        mid = spec["id"]
        plan = _MODULE_INSTALL_PLANS.get(mid) or []
        if mid in _INSTALL_HINT_OVERRIDES:
            spec["install_hint"] = _INSTALL_HINT_OVERRIDES[mid]
        if mid in _CHECK_COMMANDS_OVERRIDES:
            spec["check_commands"] = list(_CHECK_COMMANDS_OVERRIDES[mid])
        spec["requirements"] = [
            {"kind": step.get("kind"), "description": step.get("description") or ""}
            for step in plan
        ]
        plugin_step = next((s for s in plan if s.get("kind") == "claude_plugin"), None)
        if plugin_step:
            spec["plugin"] = {
                "plugin": plugin_step.get("plugin"),
                "marketplace": plugin_step.get("marketplace"),
            }
        release_step = next((s for s in plan if s.get("kind") == "release"), None)
        if release_step:
            spec["release_binaries"] = list(release_step.get("binaries") or [])


_apply_catalog_install_metadata()


def module_install_plan(module_id: str) -> list[dict[str, Any]]:
    """Retorna o plano de instalacao estatico e auditavel do modulo."""
    if module_id not in _CATALOG_BY_ID:
        raise KeyError("Modulo desconhecido: %s" % module_id)
    plan = _MODULE_INSTALL_PLANS.get(module_id) or []
    out: list[dict[str, Any]] = []
    for step in plan:
        item = dict(step)
        if "binaries" in item and isinstance(item["binaries"], list):
            item["binaries"] = list(item["binaries"])
        item["module_id"] = module_id
        out.append(item)
    return out


# ---------------------------------------------------------------------------
# Resolucao de executaveis, ambiente npm/uv, marcadores e download seguro
# ---------------------------------------------------------------------------
def _win_exe_candidates(name: str) -> list[str]:
    clean = str(name or "").strip()
    if not clean:
        return []
    if os.name == "nt":
        if Path(clean).suffix:
            return [clean]
        return [clean + ".cmd", clean + ".exe", clean + ".bat", clean]
    return [clean]


def _resolve_executable(name: str) -> str | None:
    """Resolve executaveis inclusive shims .cmd/.exe do Windows (npm.cmd etc.)."""
    for cand in _win_exe_candidates(name):
        found = shutil.which(cand)
        if found:
            return found
    return None


def _find_binary(name: str) -> str | None:
    return _resolve_executable(name)


def _installed_markers_path() -> Path:
    return paths.data_dir() / "installed_modules.json"


def _read_installed_markers() -> dict[str, Any]:
    p = _installed_markers_path()
    if not p.exists():
        return {}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def _module_install_marker(module_id: str) -> dict[str, Any] | None:
    entry = _read_installed_markers().get(module_id)
    return entry if isinstance(entry, dict) else None


def _mark_module_installed(module_id: str, detail: str = "") -> dict[str, Any]:
    with _STATE_LOCK:
        data = _read_installed_markers()
        data[module_id] = {"detail": str(detail)[:300], "at": _now_iso()}
        p = _installed_markers_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(str(tmp), str(p))
    return data[module_id]


def _find_local_tool(module_id: str, name: str) -> str | None:
    """Procura binario instalado nas pastas de dados do usuario (tools/npm/uv)."""
    names = []
    for cand in _win_exe_candidates(name):
        names.append(cand)
    if os.name == "nt" and not Path(str(name)).suffix:
        names.extend([str(name) + ".exe", str(name) + ".cmd", str(name) + ".bat"])
    bases = [
        paths.data_dir() / "tools" / module_id,
        paths.data_dir() / "npm_global",
        paths.data_dir() / "npm_global" / "bin",
        paths.data_dir() / "uv_tools" / "bin",
    ]
    seen: set[str] = set()
    for base in bases:
        key = str(base).lower()
        if key in seen:
            continue
        seen.add(key)
        if not base.is_dir():
            continue
        for cand in names:
            p = base / cand
            if p.is_file():
                return str(p)
    return None


def _module_install_env(module_id: str) -> dict[str, str]:
    """Ambiente de instalacao com prefixo npm/uv na pasta de dados e tokens do cofre."""
    data_dir = paths.data_dir()
    npm_prefix = data_dir / "npm_global"
    uv_bin = data_dir / "uv_tools" / "bin"
    uv_tools = data_dir / "uv_tools" / "tools"
    for d in (npm_prefix, uv_bin, uv_tools):
        try:
            d.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
    env = {**os.environ, **module_token_env(module_id)}
    env["npm_config_prefix"] = str(npm_prefix)
    env["UV_TOOL_BIN_DIR"] = str(uv_bin)
    env["UV_TOOL_DIR"] = str(uv_tools)
    extra = [str(npm_prefix), str(uv_bin)]
    old_path = env.get("PATH", "")
    env["PATH"] = os.pathsep.join(extra + ([old_path] if old_path else []))
    return env


def _download_file(url: str, dest: Path, timeout: int = 120) -> None:
    """Baixa arquivo https para dest com limite de tamanho (sem executar nada)."""
    req = urllib.request.Request(url, headers={"User-Agent": "Antigravity-CanalQb-Installer"})
    dest.parent.mkdir(parents=True, exist_ok=True)
    max_bytes = 300 * 1024 * 1024
    total = 0
    with urllib.request.urlopen(req, timeout=timeout) as resp, open(dest, "wb") as fh:
        while True:
            chunk = resp.read(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise ValueError("arquivo excede o limite de 300MB")
            fh.write(chunk)


def _install_release_archive(module_id: str, url: str, binaries: list[str]) -> dict[str, Any]:
    """Extrai somente binarios esperados de um zip https, bloqueando path traversal."""
    clean_url = str(url or "").strip()
    if not clean_url.lower().startswith("https://"):
        return {"ok": False, "detail": "URL insegura: somente https e permitido para download."}
    wanted: list[str] = []
    for item in binaries or []:
        base = Path(str(item or "")).name
        if base and base not in wanted:
            wanted.append(base)
    if not wanted:
        return {"ok": False, "detail": "Nenhum binario esperado informado para extracao."}
    tools_dir = paths.data_dir() / "tools" / str(module_id)
    tools_dir.mkdir(parents=True, exist_ok=True)
    archive = tools_dir / (wanted[0] + ".download.zip")
    try:
        _download_file(clean_url, archive)
        extracted: list[str] = []
        with zipfile.ZipFile(archive, "r") as zf:
            entries = {}
            for info in zf.infolist():
                if info.is_dir():
                    continue
                entries[Path(info.filename.replace("\\", "/")).name.lower()] = info
            for base in wanted:
                info = entries.get(base.lower())
                if info is None:
                    return {"ok": False, "detail": "Binario esperado nao encontrado no pacote: %s" % base}
                target = tools_dir / Path(base).name
                if target.resolve().parent != tools_dir.resolve():
                    return {"ok": False, "detail": "Caminho de extracao recusado."}
                target.write_bytes(zf.read(info))
                if os.name != "nt":
                    try:
                        target.chmod(0o755)
                    except OSError:
                        pass
                extracted.append(str(target))
        return {"ok": True, "path": extracted[0], "binaries": extracted, "detail": "binario extraido: %s" % Path(extracted[0]).name}
    except Exception as exc:
        return {"ok": False, "detail": "falha ao baixar/extrair pacote: %s" % type(exc).__name__}
    finally:
        try:
            if archive.exists():
                archive.unlink()
        except OSError:
            pass


def _run_install_step(step: dict[str, Any], env: dict[str, str], timeout: int = 900) -> dict[str, Any]:
    """Executa uma etapa estatica do plano de instalacao (sem shell)."""
    kind = str(step.get("kind") or "").strip().lower()
    if kind == "native":
        return {"ok": True, "detail": "modulo nativo"}
    if kind == "release":
        return _install_release_archive(
            str(step.get("module_id") or ""),
            str(step.get("url") or ""),
            list(step.get("binaries") or []),
        )
    argv: list[str] = []
    if kind == "npm":
        exe = _resolve_executable("npm")
        if not exe:
            return {"ok": False, "detail": "npm nao encontrado no PATH."}
        argv = [exe, "install", "-g", str(step.get("package") or "")]
    elif kind == "uv":
        exe = _resolve_executable("uv")
        if not exe:
            return {"ok": False, "detail": "uv nao encontrado no PATH."}
        argv = [exe, "tool", "install"]
        if step.get("python"):
            argv.extend(["-p", str(step.get("python"))])
        argv.append(str(step.get("package") or ""))
    elif kind == "claude_plugin":
        exe = _resolve_executable("claude")
        if not exe:
            return {"ok": False, "detail": "Claude Code CLI (claude) nao encontrado no PATH."}
        argv = [
            exe, "plugin", "install", str(step.get("plugin") or ""),
            "--marketplace", str(step.get("marketplace") or ""),
            "-y", "--json",
        ]
    elif kind == "command":
        raw = list(step.get("argv") or step.get("command") or [])
        if not raw:
            return {"ok": False, "detail": "comando vazio"}
        exe = _resolve_executable(str(raw[0]))
        if not exe:
            return {"ok": False, "detail": "executavel nao encontrado: %s" % raw[0]}
        argv = [exe] + [str(x) for x in raw[1:]]
    else:
        return {"ok": False, "detail": "tipo de etapa nao suportado: %s" % kind}
    if any(not str(a).strip() for a in argv):
        return {"ok": False, "detail": "etapa com argumento vazio"}
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        proc = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=creation_flags,
            env=env,
        )
    except Exception as exc:
        return {"ok": False, "detail": "falha ao executar %s: %s" % (kind, type(exc).__name__), "command": argv}
    if proc.returncode == 0:
        return {"ok": True, "detail": (proc.stdout or "ok").strip()[:300], "command": argv}
    detail = (proc.stderr or proc.stdout or "").strip()[:400] or ("codigo %s" % proc.returncode)
    return {"ok": False, "code": str(proc.returncode), "detail": detail, "command": argv}


_PLUGIN_CACHE: dict[str, Any] = {"at": 0.0, "ids": []}


def _claude_plugin_ids() -> list[str]:
    now = time.time()
    if now - float(_PLUGIN_CACHE.get("at") or 0.0) < 30.0:
        return list(_PLUGIN_CACHE.get("ids") or [])
    ids: list[str] = []
    try:
        exe = _resolve_executable("claude")
        if exe:
            creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
            cp = subprocess.run(
                [exe, "plugin", "list", "--json"],
                capture_output=True,
                timeout=20,
                creationflags=creation_flags,
            )
            raw = cp.stdout or b""
            text = None
            if isinstance(raw, bytes):
                for enc in ("utf-8", "utf-16", "utf-16-le"):
                    try:
                        cand = raw.decode(enc)
                        if cand.strip():
                            text = cand
                            break
                    except Exception:
                        continue
            elif isinstance(raw, str) and raw.strip():
                text = raw
            if text:
                data = json.loads(text.lstrip("\ufeff").strip())
                if isinstance(data, list):
                    for item in data:
                        if isinstance(item, dict) and item.get("id"):
                            ids.append(str(item["id"]))
    except Exception:
        ids = []
    _PLUGIN_CACHE["at"] = now
    _PLUGIN_CACHE["ids"] = ids
    return list(ids)


def _claude_plugin_present(plugin: str, marketplace: str = "") -> bool:
    name = str(plugin or "").strip().lower()
    if not name:
        return False
    for pid in _claude_plugin_ids():
        low = pid.lower()
        if low == name or low.startswith(name + "@"):
            return True
    return False


def _load_saved_config() -> dict[str, dict[str, Any]]:
    p = modules_config_path()
    if not p.exists():
        return {}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def _save_config(cfg: dict[str, dict[str, Any]]) -> None:
    p = modules_config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(str(tmp), str(p))


def _merged_entry(module_id: str, saved: dict[str, dict[str, Any]]) -> dict[str, Any]:
    spec = _CATALOG_BY_ID[module_id]
    cur = saved.get(module_id) if isinstance(saved.get(module_id), dict) else {}
    mode = _normalize_mode(cur.get("mode") or DEFAULT_MODE)
    opts = dict(spec.get("default_options") or {})
    if isinstance(cur.get("options"), dict):
        opts.update(cur["options"])
    return {
        "mode": mode,
        "trigger": str(cur.get("trigger") or spec.get("default_trigger") or ""),
        "options": opts,
        "updated_at": cur.get("updated_at") or None,
    }


def get_module_config(module_id: str) -> dict[str, Any]:
    if module_id not in _CATALOG_BY_ID:
        raise KeyError("Modulo desconhecido: %s" % module_id)
    with _STATE_LOCK:
        saved = _load_saved_config()
        return _merged_entry(module_id, saved)


def set_module_mode(
    module_id: str,
    mode: str,
    trigger: str | None = None,
    options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Atualiza o estado (on=ativado | off=desativado) e opcoes de um modulo em modules.json.

    Aplica a regra de orquestrador unico de equipe: ativar um modulo em exclusive_group
    desliga automaticamente os demais do mesmo grupo.
    """
    if module_id not in _CATALOG_BY_ID:
        raise KeyError("Modulo desconhecido: %s" % module_id)
    clean_mode = _normalize_mode(mode if mode is not None else DEFAULT_MODE)
    spec = _CATALOG_BY_ID[module_id]
    auto_disabled: list[str] = []
    with _STATE_LOCK:
        saved = _load_saved_config()
        entry = _merged_entry(module_id, saved)
        entry["mode"] = clean_mode
        if trigger is not None:
            entry["trigger"] = str(trigger).strip()[:240]
        if isinstance(options, dict):
            merged_opts = dict(entry.get("options") or {})
            for k, v in options.items():
                if k == "allowed_domains" and isinstance(v, list):
                    merged_opts[k] = [
                        str(x).strip().lower()
                        for x in v
                        if str(x).strip() and len(str(x).strip()) <= 160
                    ][:100]
                elif k == "handoff_note":
                    merged_opts[k] = bool(v)
                elif k == "only_free":
                    merged_opts[k] = bool(v)
                elif k == "max_fallbacks":
                    try:
                        merged_opts[k] = max(1, min(int(v), 5))
                    except (TypeError, ValueError):
                        pass
                else:
                    merged_opts[k] = v
            entry["options"] = merged_opts
        entry["updated_at"] = _now_iso()
        saved[module_id] = entry

        # Regra: escolher apenas UM orquestrador de equipe por vez
        group = spec.get("exclusive_group")
        if group and clean_mode != "off":
            for other in MODULE_CATALOG:
                oid = other["id"]
                if oid == module_id or other.get("exclusive_group") != group:
                    continue
                other_entry = _merged_entry(oid, saved)
                if other_entry["mode"] != "off":
                    other_entry["mode"] = "off"
                    other_entry["updated_at"] = _now_iso()
                    saved[oid] = other_entry
                    auto_disabled.append(oid)
                    append_module_log(
                        oid,
                        "INFO",
                        "Desativado automaticamente: apenas um orquestrador de equipe pode ficar ativo (%s foi ativado)." % module_id,
                    )

        _save_config(saved)
    append_module_log(module_id, "INFO", "Modo alterado para %s." % clean_mode.upper())
    return {
        "ok": True,
        "id": module_id,
        "mode": clean_mode,
        "trigger": entry["trigger"],
        "options": entry["options"],
        "auto_disabled": auto_disabled,
        "module": get_module(module_id),
    }


def check_module_health(module_id: str) -> dict[str, Any]:
    """Verifica se o modulo ou seus pre-requisitos estao disponiveis localmente."""
    if module_id not in _CATALOG_BY_ID:
        raise KeyError("Modulo desconhecido: %s" % module_id)
    spec = _CATALOG_BY_ID[module_id]
    if spec.get("native"):
        return {
            "installed": True,
            "ready": True,
            "status": "native_ready",
            "found_bin": "gateway:/v1",
            "summary": "Integrado nativamente ao gateway local (/v1 e /v1/messages).",
        }
    cmds = list(spec.get("check_commands") or [])
    primary = cmds[0] if cmds else ""
    marker = _module_install_marker(module_id)
    if module_id == "vork":
        try:
            from . import le_extensions
            hw = le_extensions.detect_gpu_and_blender()
            found_vork = _find_binary("vork") or _find_local_tool("vork", "vork")
            if not found_vork and marker:
                found_vork = str(marker.get("detail") or "installed")
            parts = []
            parts.append("vork OK" if found_vork else "vork não instalado")
            parts.append("GPU: %s" % hw["gpu_name"] if hw.get("has_gpu") else "GPU dedicada não detectada")
            parts.append("Blender: %s" % (hw["blender_path"] if hw.get("blender_installed") else "ausente"))
            return {
                "installed": bool(found_vork),
                "ready": bool(found_vork),
                "status": "installed" if found_vork else ("prereq_only" if (hw.get("has_gpu") or hw.get("blender_installed")) else "missing"),
                "found_bin": found_vork,
                "hardware": hw,
                "summary": " · ".join(parts),
            }
        except Exception:
            pass
    if marker:
        found_marker_bin = None
        if primary:
            found_marker_bin = _find_binary(primary) or _find_local_tool(module_id, primary)
        if not found_marker_bin:
            found_marker_bin = str(marker.get("detail") or "installed")
        return {
            "installed": True,
            "ready": True,
            "status": "installed",
            "found_bin": found_marker_bin,
            "summary": "Instalado pelo instalador local (%s)." % Path(found_marker_bin).name,
        }
    plugin = spec.get("plugin") or {}
    if plugin:
        plugin_name = str(plugin.get("plugin") or "")
        marketplace = str(plugin.get("marketplace") or "")
        if _claude_plugin_present(plugin_name, marketplace):
            found_claude = _find_binary("claude")
            return {
                "installed": True,
                "ready": True,
                "status": "installed",
                "found_bin": found_claude or ("plugin:" + plugin_name),
                "summary": "Plugin %s instalado no Claude Code." % plugin_name,
            }
        claude_bin = _find_binary("claude")
        if claude_bin:
            return {
                "installed": False,
                "ready": False,
                "status": "prereq_only",
                "found_bin": claude_bin,
                "summary": "Plugin %s ausente; Claude Code CLI disponível." % plugin_name,
            }
        return {
            "installed": False,
            "ready": False,
            "status": "missing",
            "found_bin": None,
            "summary": "Plugin %s não instalado e Claude Code CLI ausente." % plugin_name,
        }
    if not cmds:
        return {
            "installed": False,
            "ready": False,
            "status": "external_manual",
            "found_bin": None,
            "summary": "Ferramenta externa opcional — siga o guia de instalação.",
        }
    found_primary = _find_binary(primary) or _find_local_tool(module_id, primary)
    if found_primary:
        return {
            "installed": True,
            "ready": True,
            "status": "installed",
            "found_bin": found_primary,
            "summary": "Disponível no sistema (%s)." % Path(found_primary).name,
        }
    prereq_found = None
    for alt in cmds[1:]:
        p = _find_binary(alt) or _find_local_tool(module_id, alt)
        if p:
            prereq_found = p
            break
    if prereq_found:
        return {
            "installed": False,
            "ready": False,
            "status": "prereq_only",
            "found_bin": prereq_found,
            "summary": "Não instalado (%s ausente); pré-requisito %s disponível." % (primary, Path(prereq_found).name),
        }
    return {
        "installed": False,
        "ready": False,
        "status": "missing",
        "found_bin": None,
        "summary": "Não instalado (%s não encontrado no PATH)." % (primary or module_id),
    }


def is_module_running(module_id: str) -> bool:
    with _RUNNING_LOCK:
        info = _RUNNING_PROCS.get(module_id)
        if not info:
            return False
        proc = info.get("proc")
        if proc is not None and proc.poll() is None:
            return True
        _RUNNING_PROCS.pop(module_id, None)
        return False


def should_trigger(module_id: str, context_text: str = "", domain: str = "") -> dict[str, Any]:
    """Avalia as regras do orquestrador: desativado nunca roda; ativado respeita gatilho e confirmacoes."""
    if module_id not in _CATALOG_BY_ID:
        return {"allowed": False, "reason": "unknown_module"}
    spec = _CATALOG_BY_ID[module_id]
    cfg = get_module_config(module_id)
    mode = cfg["mode"]
    if mode == "off":
        return {"allowed": False, "reason": "module_off", "mode": mode}
    health = check_module_health(module_id)
    if not health.get("ready"):
        append_module_log(module_id, "WARN", "Gatilho ignorado: modulo nao instalado (%s)." % health.get("summary"))
        return {"allowed": False, "reason": "not_installed", "mode": mode, "health": health}
    if module_id == "reverse-api-engineer":
        allowed_domains = [str(d).lower().strip() for d in (cfg.get("options") or {}).get("allowed_domains") or []]
        clean_domain = str(domain or "").lower().strip()
        if not clean_domain or clean_domain not in allowed_domains:
            return {"allowed": False, "reason": "domain_not_authorized", "mode": mode}
        return {"allowed": True, "reason": "authorized_domain", "mode": mode}
    blob = str(context_text or "").lower()
    keywords = [str(k).lower() for k in (spec.get("trigger_keywords") or [])]
    if not keywords or any(k in blob for k in keywords):
        return {"allowed": True, "reason": "trigger_matched", "mode": mode}
    return {"allowed": False, "reason": "trigger_not_matched", "mode": mode}


def run_module_action(module_id: str, action: str = "check", confirmed: bool = False) -> dict[str, Any]:
    """Executa uma acao pre-aprovada do modulo em segundo plano com log e suporte a Parar."""
    if module_id not in _CATALOG_BY_ID:
        raise KeyError("Modulo desconhecido: %s" % module_id)
    spec = _CATALOG_BY_ID[module_id]
    cfg = get_module_config(module_id)
    clean_action = str(action or "check").strip().lower()
    if clean_action not in ("check", "install", "purge"):
        return {"ok": False, "error": "invalid_action", "message": "Acao nao suportada: %s" % clean_action}

    if clean_action != "install" and cfg["mode"] == "off":
        return {"ok": False, "error": "module_off", "message": "Módulo desativado. Ative o módulo antes de executar."}

    # Acoes que instalam ou apagam sempre exigem confirmacao explicita
    needs_confirm = clean_action in ("install", "purge")
    if needs_confirm and not confirmed:
        cmd_preview = " ".join((spec.get("run_commands") or {}).get(clean_action) or []) or spec.get("install_hint", "")
        return {
            "ok": False,
            "requires_confirmation": True,
            "action": clean_action,
            "command_preview": cmd_preview,
            "message": "Confirme antes de executar '%s' em %s." % (clean_action, spec["name"]),
        }

    if spec.get("native"):
        health = check_module_health(module_id)
        append_module_log(module_id, "INFO", "Verificacao nativa executada: %s" % health.get("summary"))
        return {"ok": True, "action": clean_action, "native": True, "health": health, "message": health.get("summary")}

    run_cmds = spec.get("run_commands") or {}
    argv = run_cmds.get(clean_action)
    if not argv:
        msg = "Este módulo usa instalação/uso guiado: %s" % (spec.get("install_hint") or spec.get("repo_url"))
        append_module_log(module_id, "INFO", msg)
        return {"ok": False, "error": "manual_command_only", "message": msg, "install_hint": spec.get("install_hint")}

    exe = shutil.which(argv[0])
    if not exe:
        if module_id == "reverse-api-engineer" and clean_action == "purge":
            from . import agent_tools
            res = agent_tools.reverse_api_purge()
            return {"ok": True, "action": "purge", "removed": res["removed"], "message": "Purge local concluído (%d arquivo(s) removido(s))." % res["removed"]}
        msg = "Executável '%s' não encontrado no PATH. Instale o pré-requisito e tente novamente." % argv[0]
        append_module_log(module_id, "WARN", msg)
        return {"ok": False, "error": "binary_not_found", "message": msg}

    if is_module_running(module_id):
        return {"ok": False, "error": "already_running", "message": "Este módulo já está executando uma tarefa."}

    cmd = [exe] + list(argv[1:])
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=creation_flags,
            env={**os.environ, **module_token_env(module_id)},
        )
    except Exception as exc:
        msg = "Falha ao iniciar processo (%s): %s" % (argv[0], exc)
        append_module_log(module_id, "ERROR", msg)
        return {"ok": False, "error": "spawn_failed", "message": msg}

    with _RUNNING_LOCK:
        _RUNNING_PROCS[module_id] = {
            "proc": proc,
            "action": clean_action,
            "started_at": _now_iso(),
            "stopped": False,
        }
    append_module_log(module_id, "INFO", "Iniciando (%s): %s" % (clean_action, " ".join(argv)))

    def _pump() -> None:
        try:
            if proc.stdout is not None:
                for raw in proc.stdout:
                    text = raw.strip()
                    if text:
                        append_module_log(module_id, "OUT", text[:400])
            code = proc.wait(timeout=300)
            append_module_log(module_id, "INFO" if code == 0 else "WARN", "Finalizado (%s) com codigo %s." % (clean_action, code))
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except Exception:
                pass
            append_module_log(module_id, "WARN", "Tempo limite excedido; processo encerrado.")
        except Exception as exc:
            append_module_log(module_id, "ERROR", "Erro no monitoramento: %s" % exc)
        finally:
            with _RUNNING_LOCK:
                cur = _RUNNING_PROCS.get(module_id)
                if cur and cur.get("proc") is proc:
                    _RUNNING_PROCS.pop(module_id, None)

    t = threading.Thread(target=_pump, name="module-%s" % module_id, daemon=True)
    t.start()
    return {
        "ok": True,
        "started": True,
        "action": clean_action,
        "pid": proc.pid,
        "message": "Execução iniciada (%s). Acompanhe nos logs ou clique em Parar." % clean_action,
    }


def stop_module(module_id: str) -> dict[str, Any]:
    """Interrompe imediatamente um processo em execucao do modulo."""
    with _RUNNING_LOCK:
        info = _RUNNING_PROCS.get(module_id)
    if not info:
        return {"ok": True, "stopped": False, "message": "Nenhum processo em execução para este módulo."}
    proc = info.get("proc")
    info["stopped"] = True
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2)
        except Exception:
            pass
    if proc is not None and getattr(proc, "stdout", None) is not None:
        try:
            proc.stdout.close()
        except Exception:
            pass
    with _RUNNING_LOCK:
        cur = _RUNNING_PROCS.get(module_id)
        if cur and cur.get("proc") is proc:
            _RUNNING_PROCS.pop(module_id, None)
    append_module_log(module_id, "WARN", "Execução interrompida pelo usuário (botão Parar).")
    return {"ok": True, "stopped": True, "message": "Processo do módulo interrompido."}


def get_module(module_id: str) -> dict[str, Any]:
    if module_id not in _CATALOG_BY_ID:
        raise KeyError("Modulo desconhecido: %s" % module_id)
    spec = _CATALOG_BY_ID[module_id]
    cfg = get_module_config(module_id)
    health = check_module_health(module_id)
    run_cmds = spec.get("run_commands") or {}
    plan = module_install_plan(module_id)
    plan_items = [dict(s) for s in plan]
    requirements = [dict(r) for r in (spec.get("requirements") or [])]
    return {
        "id": spec["id"],
        "name": spec["name"],
        "category": spec["category"],
        "phase": spec["phase"],
        "scope": spec["scope"],
        "native": bool(spec.get("native")),
        "exclusive_group": spec.get("exclusive_group") or "",
        "license": spec.get("license") or "",
        "license_warning": spec.get("license_warning") or "",
        "description": spec.get("description") or "",
        "suggested_mode": _normalize_mode(spec.get("suggested_mode") or DEFAULT_MODE),
        "requires_confirmation": bool(spec.get("requires_confirmation", True)),
        "supports_purge": bool(spec.get("supports_purge", False)),
        "can_install": bool(plan_items) and not bool(spec.get("native")),
        "can_check": "check" in run_cmds or bool(spec.get("native")),
        "requirements": requirements,
        "install_plan": plan_items,
        "repo_url": spec.get("repo_url") or "",
        "install_hint": spec.get("install_hint") or "",
        "mode": cfg["mode"],
        "trigger": cfg["trigger"],
        "options": cfg["options"],
        "updated_at": cfg["updated_at"],
        "health": health,
        "running": is_module_running(module_id),
        "tokens": [t for t in list_module_tokens() if t["module_id"] == module_id],
        "log_count": len(read_module_logs(module_id, limit=200)),
    }


def list_modules() -> dict[str, Any]:
    items = [get_module(spec["id"]) for spec in MODULE_CATALOG]
    counts = {"total": len(items), "on": 0, "off": 0, "installed": 0, "running": 0}
    categories: list[str] = []
    for it in items:
        counts[it["mode"]] = counts.get(it["mode"], 0) + 1
        if it["health"].get("installed"):
            counts["installed"] += 1
        if it["running"]:
            counts["running"] += 1
        if it["category"] not in categories:
            categories.append(it["category"])
    return {
        "config_path": str(modules_config_path()),
        "counts": counts,
        "categories": categories,
        "items": items,
    }


def install_enabled_modules() -> dict[str, Any]:
    """Instala os requisitos de TODOS os modulos ativados e conecta MCP/skills aos agentes.

    Cada modulo tem plano estatico auditavel (npm/uv/plugin/release); a falha de um
    modulo e isolada e nao interrompe os demais. Nenhum script remoto e executado
    via shell; binarios extraidos sao apenas os esperados de zips https.
    """
    installed: list[str] = []
    skipped: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    modules_report: list[dict[str, Any]] = []
    for spec in MODULE_CATALOG:
        mid = spec["id"]
        if spec.get("native"):
            installed.append(mid)
            modules_report.append({
                "id": mid, "name": spec.get("name") or mid, "ok": True,
                "status": "native", "detail": "Integrado nativamente ao gateway local.",
                "steps": [],
            })
            continue
        plan = module_install_plan(mid)
        if not plan:
            skipped.append({"id": mid, "reason": "sem plano de instalacao"})
            modules_report.append({
                "id": mid, "name": spec.get("name") or mid, "ok": False,
                "status": "skipped", "detail": "sem plano de instalacao", "steps": [],
            })
            continue
        health = check_module_health(mid)
        if health.get("ready"):
            installed.append(mid)
            modules_report.append({
                "id": mid, "name": spec.get("name") or mid, "ok": True,
                "status": "already_installed",
                "detail": str(health.get("summary") or "ja instalado"),
                "steps": [],
            })
            continue
        env = _module_install_env(mid)
        step_results: list[dict[str, Any]] = []
        module_ok = True
        failure_detail = ""
        for step in plan:
            kind = str(step.get("kind") or "")
            append_module_log(mid, "INFO", "Executando requisito (%s): %s" % (kind, step.get("description") or ""))
            res = _run_install_step(step, env)
            entry = {
                "kind": kind,
                "ok": bool(res.get("ok")),
                "detail": str(res.get("detail") or "")[:300],
            }
            step_results.append(entry)
            if not res.get("ok"):
                module_ok = False
                failure_detail = entry["detail"] or "falha na etapa %s" % kind
                break
        if module_ok:
            installed.append(mid)
            detail = step_results[-1]["detail"] if step_results else "instalado"
            _mark_module_installed(mid, detail=detail or "instalado")
            append_module_log(mid, "INFO", "Instalação concluída pelo instalador local (%s)." % ", ".join(s["kind"] for s in step_results))
            modules_report.append({
                "id": mid, "name": spec.get("name") or mid, "ok": True,
                "status": "installed", "detail": detail, "steps": step_results,
            })
        else:
            failed_entry: dict[str, Any] = {"id": mid, "error": failure_detail}
            failed.append(failed_entry)
            append_module_log(mid, "WARN", "Instalação falhou: %s" % failure_detail)
            modules_report.append({
                "id": mid, "name": spec.get("name") or mid, "ok": False,
                "status": "failed", "detail": failure_detail, "steps": step_results,
            })
    from . import agent_tools
    sync = agent_tools.sync_mcp_to_agents()
    all_ok = len(failed) == 0
    append_module_log("installer", "INFO" if all_ok else "WARN", "Pacote de módulos ativados: %d instalado(s), %d ignorado(s), %d falha(s); agentes MCP: %d." % (
        len(installed), len(skipped), len(failed), sync.get("connected_count", 0),
    ))
    return {
        "ok": all_ok,
        "installed": installed,
        "installed_count": len(installed),
        "skipped_count": len(skipped),
        "skipped": skipped,
        "failed_count": len(failed),
        "failed": failed,
        "modules": modules_report,
        "agents": sync,
    }


def test_enabled_modules() -> dict[str, Any]:
    """Valida cada modulo ativado: saude, executavel e ferramenta MCP correspondente."""
    from . import mcp_bridge

    tools_by_module: dict[str, list[str]] = {}
    for req_ids, tool_def in mcp_bridge.MODULE_MCP_TOOLS:
        tname = str(tool_def.get("name") or "")
        for rid in req_ids:
            if tname and tname not in tools_by_module.setdefault(rid, []):
                tools_by_module[rid].append(tname)

    items: list[dict[str, Any]] = []
    passed = 0
    failed = 0
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    for spec in MODULE_CATALOG:
        mid = spec["id"]
        tools = tools_by_module.get(mid, [])
        health = check_module_health(mid)
        ready = bool(health.get("ready"))
        probe_ok = True
        detail = str(health.get("summary") or "")
        if not spec.get("native") and ready:
            cmds = list(spec.get("check_commands") or [])
            primary = cmds[0] if cmds else ""
            if primary:
                exe = _resolve_executable(primary)
                if not exe:
                    probe_ok = False
                    detail = "executável ausente: %s" % primary
                elif mid != "cc-switch":
                    try:
                        cp = subprocess.run(
                            [exe, "--version"],
                            capture_output=True, text=True, encoding="utf-8", errors="replace",
                            timeout=20, creationflags=creation_flags,
                        )
                        if cp.returncode != 0:
                            cp2 = subprocess.run(
                                [exe, "--help"],
                                capture_output=True, text=True, encoding="utf-8", errors="replace",
                                timeout=20, creationflags=creation_flags,
                            )
                            if cp2.returncode != 0:
                                probe_ok = False
                                detail = "executável respondeu código %s" % cp.returncode
                    except Exception as exc:
                        probe_ok = False
                        detail = "falha ao testar executável (%s)" % type(exc).__name__
        tools_ok = bool(tools)
        if not tools_ok:
            detail = (detail + " | sem ferramenta MCP").strip(" |")
        ok = bool(ready and probe_ok and tools_ok)
        if ok:
            passed += 1
        else:
            failed += 1
        items.append({
            "id": mid,
            "name": spec.get("name") or mid,
            "ok": ok,
            "ready": ready,
            "probe_ok": probe_ok,
            "tools": tools,
            "detail": detail,
        })
    append_module_log("installer", "INFO" if failed == 0 else "WARN", "Teste dos módulos: %d ok, %d falha(s)." % (passed, failed))
    return {
        "ok": failed == 0,
        "total": len(items),
        "passed": passed,
        "failed": failed,
        "items": items,
    }


def cross_provider_router_settings() -> dict[str, Any]:
    """Configuracao efetiva do roteador nativo cross-provider (estilo FreeLLMAPI)."""
    cfg = get_module_config("freellmapi-router")
    opts = cfg.get("options") or {}
    return {
        "mode": cfg["mode"],
        "handoff_note": bool(opts.get("handoff_note", True)),
        "only_free": bool(opts.get("only_free", True)),
        "max_fallbacks": max(1, min(int(opts.get("max_fallbacks", 3) or 3), 5)),
    }
