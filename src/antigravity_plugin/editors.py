"""Integracao com WorkBuddyAI e editores VSCode-style instalados no computador."""
from __future__ import annotations

import datetime
import json
import os
import re
import shutil
from pathlib import Path

try:  # Python 3.11+
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.10
    tomllib = None  # type: ignore[assignment]

from . import db, providers, proxy_manager

# Top 100 editores/forks no estilo VSCode (id, nome, nomes de executaveis, pastas candidatas)
VSCODE_STYLE_APPS: list[tuple[str, str, tuple[str, ...], tuple[str, ...]]] = [
    ("vscode", "Visual Studio Code", ("Code.exe",), ("Microsoft VS Code", "Visual Studio Code")),
    ("vscode-insiders", "Visual Studio Code Insiders", ("Code - Insiders.exe",), ("Microsoft VS Code Insiders",)),
    ("vscodium", "VSCodium", ("VSCodium.exe",), ("VSCodium",)),
    ("cursor", "Cursor", ("Cursor.exe",), ("Cursor", "cursor")),
    ("windsurf", "Windsurf", ("Windsurf.exe",), ("Windsurf", "Codeium")),
    ("trae", "Trae", ("Trae.exe",), ("Trae",)),
    ("trae-cn", "Trae CN", ("Trae CN.exe",), ("Trae CN",)),
    ("kiro", "Kiro", ("Kiro.exe",), ("Kiro",)),
    ("positron", "Positron", ("Positron.exe",), ("Positron",)),
    ("void", "Void", ("Void.exe",), ("Void",)),
    ("theia", "Theia IDE", ("TheiaIDE.exe", "Theia.exe"), ("Theia IDE", "Theia")),
    ("eclipse-theia", "Eclipse Theia", ("theia.exe",), ("Eclipse Theia",)),
    ("code-oss", "Code OSS", ("code-oss.exe",), ("Code OSS",)),
    ("openvscode", "OpenVSCode Server", ("openvscode-server.exe",), ("OpenVSCode Server",)),
    ("gitpod", "Gitpod Desktop", ("Gitpod.exe",), ("Gitpod",)),
    ("qoder", "Qoder", ("Qoder.exe",), ("Qoder",)),
    ("workbuddy", "WorkBuddy AI", ("WorkBuddyAI.exe",), ("WorkBuddyAI",)),
    ("codebuddy", "CodeBuddy", ("CodeBuddy.exe",), ("CodeBuddy",)),
    ("antigravity", "Antigravity IDE", ("Antigravity IDE.exe",), ("Antigravity IDE",)),
    ("arduino-ide", "Arduino IDE 2", ("Arduino IDE.exe",), ("Arduino IDE",)),
    ("zed", "Zed", ("Zed.exe",), ("Zed",)),
    ("lapce", "Lapce", ("lapce.exe",), ("Lapce",)),
    ("lite-xl", "Lite XL", ("lite-xl.exe",), ("Lite XL",)),
    ("pulsar", "Pulsar", ("Pulsar.exe",), ("Pulsar",)),
    ("codium", "Codium", ("Codium.exe",), ("Codium",)),
    ("kiro-cli", "Kiro CLI", ("kiro.exe",), ("Kiro CLI",)),
    ("augment", "Augment Code", ("Augment.exe",), ("Augment",)),
    ("continue", "Continue", ("continue.exe",), ("Continue",)),
    ("cline", "Cline", ("Cline.exe",), ("Cline",)),
    ("roo-code", "Roo Code", ("RooCode.exe",), ("Roo Code",)),
    ("kilo-code", "Kilo Code", ("KiloCode.exe",), ("Kilo Code",)),
    ("codeium", "Codeium", ("Codeium.exe",), ("Codeium",)),
    ("sourcegraph", "Sourcegraph Cody", ("Cody.exe",), ("Cody",)),
    ("tabnine", "Tabnine", ("Tabnine.exe",), ("Tabnine",)),
    ("blackbox", "Blackbox AI", ("Blackbox.exe",), ("Blackbox",)),
    ("phind", "Phind", ("Phind.exe",), ("Phind",)),
    ("supercode", "Supercode", ("Supercode.exe",), ("Supercode",)),
    ("aider", "Aider", ("Aider.exe",), ("Aider",)),
    ("opencode", "OpenCode", ("opencode.exe", "OpenCode.exe"), ("OpenCode", "opencode")),
    ("melty", "Melty", ("Melty.exe",), ("Melty",)),
    ("pearai", "PearAI", ("PearAI.exe",), ("PearAI",)),
    ("bolt", "Bolt", ("Bolt.exe",), ("Bolt",)),
    ("boltai", "BoltAI", ("BoltAI.exe",), ("BoltAI",)),
    ("cursor-linux", "Cursor (Linux)", ("cursor",), ("cursor",)),
    ("windsurf-next", "Windsurf Next", ("Windsurf - Next.exe",), ("Windsurf Next",)),
    ("trae-next", "Trae Next", ("Trae Next.exe",), ("Trae Next",)),
    ("kiro-next", "Kiro Next", ("Kiro Next.exe",), ("Kiro Next",)),
    ("positron-next", "Positron Next", ("Positron - Next.exe",), ("Positron Next",)),
    ("code-server", "code-server", ("code-server.exe", "code-server.cmd"), ("code-server",)),
    ("codespaces", "GitHub Codespaces", ("Codespaces.exe",), ("Codespaces",)),
    ("devbox", "JetBrains Devbox", ("Devbox.exe",), ("Devbox",)),
    ("fleet", "JetBrains Fleet", ("fleet.exe", "Fleet.exe"), ("Fleet",)),
    ("android-studio-vscode", "Android Studio Code", ("AndroidStudioCode.exe",), ("Android Studio Code",)),
    ("vscode-web", "VS Code Web", ("vscode-web.exe",), ("VS Code Web",)),
    ("codex", "Codex Desktop", ("Codex.exe",), ("Codex",)),
    ("claude-code", "Claude Code", ("claude-code.exe",), ("Claude Code",)),
    ("gemini-cli", "Gemini CLI", ("gemini.exe",), ("Gemini CLI",)),
    ("qwen-code", "Qwen Code", ("qwen-code.exe",), ("Qwen Code",)),
    ("kilo", "Kilo", ("Kilo.exe",), ("Kilo",)),
    ("deepwiki", "DeepWiki", ("DeepWiki.exe",), ("DeepWiki",)),
    ("sourcegraph-amp", "Sourcegraph Amp", ("Amp.exe",), ("Amp",)),
    ("openhands", "OpenHands", ("OpenHands.exe",), ("OpenHands",)),
    ("devin", "Devin Desktop", ("Devin.exe",), ("Devin",)),
    ("factory", "Factory Droid", ("Droid.exe",), ("Factory", "Droid")),
    ("replit", "Replit Desktop", ("Replit.exe",), ("Replit",)),
    ("stackblitz", "StackBlitz", ("StackBlitz.exe",), ("StackBlitz",)),
    ("codesandbox", "CodeSandbox", ("CodeSandbox.exe",), ("CodeSandbox",)),
    ("gitpod-next", "Gitpod Next", ("Gitpod Next.exe",), ("Gitpod Next",)),
    ("gitpod-classic", "Gitpod Classic", ("Gitpod Classic.exe",), ("Gitpod Classic",)),
    ("codium-ai", "CodiumAI", ("CodiumAI.exe",), ("CodiumAI",)),
    ("qodo", "Qodo", ("Qodo.exe",), ("Qodo",)),
    ("tabby", "Tabby", ("Tabby.exe",), ("Tabby",)),
    ("refact", "Refact", ("Refact.exe",), ("Refact",)),
    ("refact-ai", "Refact.ai", ("RefactAI.exe",), ("Refact.ai",)),
    ("roocode", "Roo Code", ("Roo.exe",), ("RooCode",)),
    ("cline-cli", "Cline CLI", ("cline.exe",), ("Cline CLI",)),
    ("gemini-ide", "Gemini IDE", ("GeminiIDE.exe",), ("Gemini IDE",)),
    ("grok-code", "Grok Code", ("GrokCode.exe",), ("Grok Code",)),
    ("grok-ide", "Grok IDE", ("GrokIDE.exe",), ("Grok IDE",)),
    ("mistral-code", "Mistral Code", ("MistralCode.exe",), ("Mistral Code",)),
    ("codestral", "Codestral Desktop", ("Codestral.exe",), ("Codestral",)),
    ("llama-ide", "Llama IDE", ("LlamaIDE.exe",), ("Llama IDE",)),
    ("ollama-ide", "Ollama IDE", ("OllamaIDE.exe",), ("Ollama IDE",)),
    ("lmstudio-ide", "LM Studio IDE", ("LMStudioIDE.exe",), ("LM Studio IDE",)),
    ("jan-ide", "Jan IDE", ("JanIDE.exe",), ("Jan IDE",)),
    ("gpt4all-ide", "GPT4All IDE", ("GPT4AllIDE.exe",), ("GPT4All IDE",)),
    ("open-webui", "Open WebUI Desktop", ("OpenWebUI.exe",), ("Open WebUI",)),
    ("anythingllm", "AnythingLLM", ("AnythingLLM.exe",), ("AnythingLLM",)),
    ("msty", "Msty", ("Msty.exe",), ("Msty",)),
    ("chatbox", "Chatbox", ("Chatbox.exe",), ("Chatbox",)),
    ("cherry-studio", "Cherry Studio", ("CherryStudio.exe",), ("Cherry Studio",)),
    ("lobechat", "LobeChat", ("LobeChat.exe",), ("LobeChat",)),
    ("big-agi", "Big-AGI", ("BigAGI.exe",), ("Big-AGI",)),
    ("librechat", "LibreChat", ("LibreChat.exe",), ("LibreChat",)),
    ("sillytavern", "SillyTavern", ("SillyTavern.exe",), ("SillyTavern",)),
    ("codegpt", "CodeGPT", ("CodeGPT.exe",), ("CodeGPT",)),
    ("codeium-next", "Codeium Next", ("Codeium Next.exe",), ("Codeium Next",)),
    ("windmill", "Windmill", ("Windmill.exe",), ("Windmill",)),
    ("raycast-ai", "Raycast AI", ("Raycast.exe",), ("Raycast",)),
]

def _exe_candidates(folders: tuple[str, ...], exes: tuple[str, ...]) -> list[Path]:
    roots = [
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs",
        Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")),
        Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")),
    ]
    out: list[Path] = []
    for root in roots:
        for folder in folders:
            for exe in exes:
                out.append(root / folder / exe)
                if root.name == "Programs":
                    out.append(root / folder / "bin" / exe)
    return out

def detect_editors() -> list[dict]:
    found: list[dict] = []
    for app_id, name, exes, folders in VSCODE_STYLE_APPS:
        exe_path = ""
        for cand in _exe_candidates(folders, exes):
            if cand.is_file():
                exe_path = str(cand)
                break
        if not exe_path:
            continue
        found.append({
            "id": app_id, "name": name, "exe": exe_path,
            "supported": app_id in ("workbuddy", "antigravity"),
        })
    return found

# ---------------------------------------------------------------------------
# Catalogo de aplicativos com agentes/IA baseados em VS Code (editores, forks e extensoes)
# ---------------------------------------------------------------------------
def _favicon(domain: str) -> str:
    return "https://www.google.com/s2/favicons?domain=%s&sz=128" % domain


AI_AGENT_APPS: list[dict] = [
    # Editores / forks baseados em VS Code / Code OSS
    {
        "id": "antigravity", "name": "Google Antigravity", "vendor": "Google",
        "kind": "IDE agêntico (fork VS Code)",
        "description": "Plataforma de desenvolvimento agêntica do Google com agentes paralelos e integração com Gemini e Claude.",
        "website": "https://antigravity.google/", "logo": "assets/tray.ico",
        "exes": ("Antigravity IDE.exe",), "folders": ("Antigravity IDE",), "extension_tokens": (),
        "cli_commands": ("agy",),
    },
    {
        "id": "workbuddy", "name": "WorkBuddy AI", "vendor": "Tencent",
        "kind": "Agente desktop / IDE compatível com VS Code",
        "description": "Agente de IA para produtividade, programação e automação de tarefas; aceita modelos customizados via models.json.",
        "website": "https://www.workbuddy.ai/", "logo": _favicon("workbuddy.ai"),
        "exes": ("WorkBuddyAI.exe",), "folders": ("WorkBuddyAI",), "extension_tokens": (),
        "workbuddy_config": True,
    },
    {
        "id": "codebuddy", "name": "CodeBuddy IDE", "vendor": "Tencent",
        "kind": "IDE e assistente de código (base VS Code)",
        "description": "IDE e agente de programação da Tencent com Craft, Plan, MCP e integração ao ecossistema Tencent Cloud.",
        "website": "https://www.codebuddy.ai/", "logo": _favicon("copilot.tencent.com"),
        "exes": ("CodeBuddy.exe", "CodeBuddy IDE.exe"), "folders": ("CodeBuddy", "CodeBuddy IDE"),
        "extension_tokens": ("tencent-cloud.coding-copilot", "codebuddy"),
    },
    {
        "id": "cursor", "name": "Cursor", "vendor": "Anysphere",
        "kind": "IDE (fork VS Code)",
        "description": "IDE com Tab completion, Composer, modo agente e agentes em segundo plano usando Claude, GPT ou Gemini.",
        "website": "https://cursor.com/", "logo": _favicon("cursor.com"),
        "exes": ("Cursor.exe",), "folders": ("Cursor", "cursor"), "extension_tokens": (),
    },
    {
        "id": "windsurf", "name": "Windsurf", "vendor": "Cognition",
        "kind": "IDE (fork VS Code)",
        "description": "IDE agêntico com Cascade para raciocínio sobre o repositório e edições em múltiplos arquivos.",
        "website": "https://windsurf.com/", "logo": _favicon("windsurf.com"),
        "exes": ("Windsurf.exe", "Windsurf - Next.exe"), "folders": ("Windsurf", "Codeium", "Windsurf Next"),
        "extension_tokens": (),
    },
    {
        "id": "trae", "name": "Trae", "vendor": "ByteDance",
        "kind": "IDE (fork VS Code)",
        "description": "IDE nativo de IA com chat, modo agente multiarquivo, Builder e SOLO para tarefas ponta a ponta.",
        "website": "https://www.trae.ai/", "logo": _favicon("trae.ai"),
        "exes": ("Trae.exe", "Trae CN.exe"), "folders": ("Trae", "Trae CN"), "extension_tokens": (),
    },
    {
        "id": "kiro", "name": "Kiro", "vendor": "AWS",
        "kind": "IDE agêntico (fork Code OSS)",
        "description": "IDE da AWS com desenvolvimento guiado por especificações, tarefas e agentes autônomos.",
        "website": "https://kiro.dev/", "logo": _favicon("kiro.dev"),
        "exes": ("Kiro.exe", "Kiro Next.exe"), "folders": ("Kiro", "Kiro Next"), "extension_tokens": (),
    },
    {
        "id": "qoder", "name": "Qoder", "vendor": "Alibaba",
        "kind": "IDE agêntico (fork Code OSS)",
        "description": "IDE agêntico da Alibaba com Quest Mode, Repo Wiki, Spec-driven e execução de tarefas longas.",
        "website": "https://qoder.com/", "logo": _favicon("qoder.com"),
        "exes": ("Qoder.exe",), "folders": ("Qoder",), "extension_tokens": (),
    },
    {
        "id": "void", "name": "Void", "vendor": "Void Editor",
        "kind": "IDE open source (fork VS Code)",
        "description": "Editor open source com agentes de IA, alternativa comunitária ao Cursor.",
        "website": "https://voideditor.com/", "logo": _favicon("voideditor.com"),
        "exes": ("Void.exe",), "folders": ("Void",), "extension_tokens": (),
    },
    {
        "id": "pearai", "name": "PearAI", "vendor": "PearAI",
        "kind": "IDE open source (fork VS Code)",
        "description": "IDE de IA open source com chat, agentes e suporte a modelos locais e provedores externos.",
        "website": "https://www.trypear.ai/", "logo": _favicon("trypear.ai"),
        "exes": ("PearAI.exe",), "folders": ("PearAI",), "extension_tokens": (),
    },
    {
        "id": "positron", "name": "Positron", "vendor": "Posit",
        "kind": "IDE (fork VS Code)",
        "description": "IDE da Posit para ciência de dados com assistente de IA integrado e compatibilidade com extensões VS Code.",
        "website": "https://positron.posit.co/", "logo": _favicon("posit.co"),
        "exes": ("Positron.exe", "Positron - Next.exe"), "folders": ("Positron", "Positron Next"),
        "extension_tokens": (),
    },
    {
        "id": "comate", "name": "Comate AI IDE", "vendor": "Baidu",
        "kind": "IDE e extensão (base Code OSS/VS Code)",
        "description": "Assistente de programação da Baidu com modo agente e IDE próprio baseado no ecossistema VS Code.",
        "website": "https://comate.baidu.com/", "logo": _favicon("comate.baidu.com"),
        "exes": ("Comate.exe", "Comate IDE.exe"), "folders": ("Comate", "Comate IDE", "Baidu Comate"),
        "extension_tokens": ("comate", "baidu"),
    },
    {
        "id": "vscode", "name": "Visual Studio Code", "vendor": "Microsoft",
        "kind": "Editor base VS Code",
        "description": "Editor da Microsoft com GitHub Copilot e amplo ecossistema de extensões de agentes de IA.",
        "website": "https://code.visualstudio.com/", "logo": _favicon("code.visualstudio.com"),
        "exes": ("Code.exe",), "folders": ("Microsoft VS Code", "Visual Studio Code"), "extension_tokens": (),
    },
    {
        "id": "vscode-insiders", "name": "VS Code Insiders", "vendor": "Microsoft",
        "kind": "Editor base VS Code (canal de testes)",
        "description": "Canal de pré-visualização do Visual Studio Code com recursos de IA antes do lançamento estável.",
        "website": "https://code.visualstudio.com/insiders/", "logo": _favicon("code.visualstudio.com"),
        "exes": ("Code - Insiders.exe",), "folders": ("Microsoft VS Code Insiders", "Visual Studio Code Insiders"),
        "extension_tokens": (),
    },
    {
        "id": "vscodium", "name": "VSCodium", "vendor": "VSCodium",
        "kind": "Editor open source (base VS Code)",
        "description": "Distribuição livre do VS Code sem telemetria da Microsoft, compatível com extensões e agentes de IA.",
        "website": "https://vscodium.com/", "logo": _favicon("vscodium.com"),
        "exes": ("VSCodium.exe",), "folders": ("VSCodium",), "extension_tokens": (),
    },
    # Extensões e agentes para VS Code / editores compatíveis
    {
        "id": "github-copilot", "name": "GitHub Copilot", "vendor": "Microsoft / GitHub",
        "kind": "Extensão VS Code / agente",
        "description": "Completions, chat e modo agente integrados ao VS Code, com ecossistema GitHub e revisão de código.",
        "website": "https://github.com/features/copilot", "logo": _favicon("github.com"),
        "exes": (), "folders": (), "extension_tokens": ("github.copilot",),
        "cli_commands": ("copilot",),
    },
    {
        "id": "gemini-code-assist", "name": "Gemini Code Assist", "vendor": "Google",
        "kind": "Extensão VS Code",
        "description": "Assistente de código com modelos Gemini integrado ao VS Code e ao Google Cloud.",
        "website": "https://codeassist.google/", "logo": _favicon("google.com"),
        "exes": (), "folders": (), "extension_tokens": ("google.geminicodeassist",),
        "cli_commands": ("gemini",),
    },
    {
        "id": "claude-code", "name": "Claude Code", "vendor": "Anthropic",
        "kind": "Extensão VS Code / agente",
        "description": "Agente de programação da Anthropic para tarefas grandes, com extensão para VS Code e uso via terminal.",
        "website": "https://claude.com/product/claude-code", "logo": _favicon("claude.ai"),
        "exes": (), "folders": (), "extension_tokens": ("anthropic.claude-code", "claude-code"),
        "cli_commands": ("claude", "claude-code"),
    },
    {
        "id": "codex", "name": "Codex", "vendor": "OpenAI",
        "kind": "Extensão VS Code / agente",
        "description": "Agente de código da OpenAI com extensão para VS Code, execução local e delegação de tarefas na nuvem.",
        "website": "https://openai.com/codex/", "logo": _favicon("openai.com"),
        "exes": (), "folders": (), "extension_tokens": ("openai.chatgpt", "openai.codex", "openai."),
        "cli_commands": ("codex",),
    },
    {
        "id": "cline", "name": "Cline", "vendor": "Cline Bot",
        "kind": "Extensão VS Code (agente open source)",
        "description": "Agente open source com aprovação passo a passo, suporte a MCP e qualquer provedor de modelo.",
        "website": "https://cline.bot/", "logo": _favicon("cline.bot"),
        "exes": (), "folders": (), "extension_tokens": ("saoudrizwan.claude-dev", "cline"),
        "cli_commands": ("cline",),
    },
    {
        "id": "kilo-code", "name": "Kilo Code", "vendor": "Kilo",
        "kind": "Extensão VS Code (agente open source)",
        "description": "Agente open source com modos Code, Plan, Ask, Debug e Review, além de mais de 500 modelos.",
        "website": "https://kilo.ai/", "logo": _favicon("kilo.ai"),
        "exes": (), "folders": (), "extension_tokens": ("kilocode.kilo-code", "kilocode"),
    },
    {
        "id": "continue", "name": "Continue", "vendor": "Continue",
        "kind": "Extensão VS Code (chat/agente open source)",
        "description": "Chat, autocomplete e agentes open source com suporte a modelos locais e provedores personalizados.",
        "website": "https://continue.dev/", "logo": _favicon("continue.dev"),
        "exes": (), "folders": (), "extension_tokens": ("continue.continue",),
    },
    {
        "id": "roo-code", "name": "Roo Code", "vendor": "Roo Code (legado)",
        "kind": "Extensão VS Code (agente legado)",
        "description": "Agente open source derivado do Cline; projeto arquivado em 2026, com migração recomendada para o Kilo Code.",
        "website": "https://github.com/RooCodeInc/Roo-Code", "logo": _favicon("github.com"),
        "exes": (), "folders": (), "extension_tokens": ("rooveterinaryinc.roo-cline",),
    },
    {
        "id": "amazon-q", "name": "Amazon Q Developer", "vendor": "AWS",
        "kind": "Extensão VS Code / agente",
        "description": "Assistente e agente de código da AWS com integração a serviços de nuvem e Java, Python e .NET.",
        "website": "https://aws.amazon.com/q/developer/", "logo": _favicon("aws.amazon.com"),
        "exes": (), "folders": (), "extension_tokens": ("amazonwebservices.amazon-q-vscode", "amazon-q", "aws.amazon"),
    },
    {
        "id": "augment", "name": "Augment Code", "vendor": "Augment",
        "kind": "Extensão VS Code / agente",
        "description": "Agente focado em bases de código grandes, com compreensão de contexto e revisão de mudanças.",
        "website": "https://www.augmentcode.com/", "logo": _favicon("augmentcode.com"),
        "exes": (), "folders": (), "extension_tokens": ("augment.vscode-augment", "augment"),
    },
    {
        "id": "cody", "name": "Sourcegraph Cody", "vendor": "Sourcegraph",
        "kind": "Extensão VS Code",
        "description": "Assistente de código com busca contextual no repositório e integração com o ecossistema Sourcegraph.",
        "website": "https://sourcegraph.com/docs/cody", "logo": _favicon("sourcegraph.com"),
        "exes": (), "folders": (), "extension_tokens": ("sourcegraph.cody-ai", "sourcegraph"),
    },
    {
        "id": "tabnine", "name": "Tabnine", "vendor": "Tabnine",
        "kind": "Extensão VS Code",
        "description": "Assistente de código com foco em privacidade, opções enterprise e modelos hospedados ou locais.",
        "website": "https://www.tabnine.com/", "logo": _favicon("tabnine.com"),
        "exes": (), "folders": (), "extension_tokens": ("tabnine.tabnine-vscode", "tabnine"),
    },
    {
        "id": "qodo", "name": "Qodo", "vendor": "Qodo",
        "kind": "Extensão VS Code",
        "description": "Ferramentas de qualidade, testes e revisão de código com agentes de IA para desenvolvedores.",
        "website": "https://www.qodo.ai/", "logo": _favicon("qodo.ai"),
        "exes": (), "folders": (), "extension_tokens": ("qodo", "codiumai", "codium"),
    },
    {
        "id": "codegpt", "name": "CodeGPT", "vendor": "CodeGPT",
        "kind": "Extensão VS Code",
        "description": "Extensão para usar múltiplos provedores e modelos de IA no VS Code, com agentes e chat.",
        "website": "https://www.codegpt.co/", "logo": _favicon("codegpt.co"),
        "exes": (), "folders": (), "extension_tokens": ("danielsanmedium.dscodegpt", "codegpt"),
    },
    {
        "id": "blackbox", "name": "Blackbox AI", "vendor": "Blackbox",
        "kind": "Extensão VS Code",
        "description": "Assistente de código com busca, chat, autocomplete e geração de código a partir de linguagem natural.",
        "website": "https://www.blackbox.ai/", "logo": _favicon("blackbox.ai"),
        "exes": (), "folders": (), "extension_tokens": ("blackboxapp.blackbox", "blackbox"),
    },
    {
        "id": "tabby", "name": "Tabby", "vendor": "TabbyML",
        "kind": "Extensão VS Code / assistente self-hosted",
        "description": "Assistente de código open source e auto-hospedável com autocomplete e chat para equipes.",
        "website": "https://www.tabbyml.com/", "logo": _favicon("tabbyml.com"),
        "exes": (), "folders": (), "extension_tokens": ("tabbyml", "tabby"),
    },
    {
        "id": "refact", "name": "Refact.ai", "vendor": "Refact",
        "kind": "Extensão VS Code / agente open source",
        "description": "Agente de programação open source com chat, completions e edição de código com contexto do repositório.",
        "website": "https://refact.ai/", "logo": _favicon("refact.ai"),
        "exes": (), "folders": (), "extension_tokens": ("refact", "smallcloud"),
    },
    {
        "id": "codegeex", "name": "CodeGeeX", "vendor": "Zhipu AI",
        "kind": "Extensão VS Code",
        "description": "Extensão de código com IA da Zhipu AI com autocomplete, chat e agentes para múltiplas linguagens.",
        "website": "https://codegeex.cn/", "logo": _favicon("codegeex.cn"),
        "exes": (), "folders": (), "extension_tokens": ("aminer.codegeex", "codegeex"),
    },
]

AI_AGENT_APPS.extend([
    # Editores/IDEs em nuvem ou plataformas baseadas em VS Code/Code OSS
    {
        "id": "firebase-studio", "name": "Firebase Studio", "vendor": "Google",
        "kind": "IDE em nuvem (base Code OSS)",
        "description": "Ambiente de desenvolvimento com agentes de IA do Google para criar apps full-stack direto no navegador.",
        "website": "https://firebase.studio/", "logo": _favicon("firebase.google.com"),
        "exes": (), "folders": (), "extension_tokens": ("firebase",),
    },
    {
        "id": "theia-ide", "name": "Theia IDE / Eclipse Theia", "vendor": "Eclipse Foundation",
        "kind": "IDE/plataforma (arquitetura VS Code)",
        "description": "Plataforma de IDE open source compatível com a arquitetura de extensões do VS Code e com recursos de IA.",
        "website": "https://theia-ide.org/", "logo": _favicon("eclipse.org"),
        "exes": ("TheiaIDE.exe", "Theia.exe", "theia.exe"), "folders": ("Theia IDE", "Theia", "Eclipse Theia"),
        "extension_tokens": ("theia",),
    },
    {
        "id": "code-server", "name": "code-server (Coder)", "vendor": "Coder",
        "kind": "VS Code no navegador",
        "description": "VS Code executado em servidor/navegador, compatível com extensões de agentes e modelos de IA.",
        "website": "https://coder.com/docs/code-server", "logo": _favicon("coder.com"),
        "exes": ("code-server.exe", "code-server.cmd"), "folders": ("code-server", "coder"),
        "extension_tokens": (),
    },
    {
        "id": "gitpod", "name": "Gitpod", "vendor": "Gitpod",
        "kind": "IDE em nuvem (VS Code no navegador)",
        "description": "Ambientes de desenvolvimento efêmeros na nuvem com VS Code e agentes de IA integrados.",
        "website": "https://www.gitpod.io/", "logo": _favicon("www.gitpod.io"),
        "exes": ("Gitpod.exe", "Gitpod Next.exe", "Gitpod Classic.exe"),
        "folders": ("Gitpod", "Gitpod Next", "Gitpod Classic"), "extension_tokens": (),
    },
    {
        "id": "github-codespaces", "name": "GitHub Codespaces", "vendor": "GitHub / Microsoft",
        "kind": "VS Code em nuvem",
        "description": "Ambiente VS Code hospedado no GitHub com GitHub Copilot e extensões de agentes de IA.",
        "website": "https://github.com/features/codespaces", "logo": _favicon("github.com"),
        "exes": ("Codespaces.exe",), "folders": ("Codespaces",), "extension_tokens": (),
    },
    {
        "id": "eclipse-che", "name": "Eclipse Che", "vendor": "Eclipse Foundation",
        "kind": "IDE em Kubernetes (editor VS Code)",
        "description": "IDE open source para Kubernetes com editor baseado no VS Code e suporte a extensões e agentes de IA.",
        "website": "https://eclipse.dev/che/", "logo": _favicon("eclipse.org"),
        "exes": (), "folders": (), "extension_tokens": (),
    },
    {
        "id": "openshift-dev-spaces", "name": "Red Hat OpenShift Dev Spaces", "vendor": "Red Hat",
        "kind": "IDE em Kubernetes (base VS Code)",
        "description": "Ambiente de desenvolvimento em OpenShift com editor VS Code, extensões e assistentes de IA.",
        "website": "https://www.redhat.com/en/technologies/cloud-computing/openshift/dev-spaces",
        "logo": _favicon("redhat.com"), "exes": (), "folders": (), "extension_tokens": (),
    },
    # Extensoes e agentes adicionais
    {
        "id": "codeium", "name": "Codeium (legado Windsurf)", "vendor": "Codeium / Cognition",
        "kind": "Extensão VS Code (legado)",
        "description": "Extensão legada de autocomplete e chat com IA do ecossistema Codeium/Windsurf.",
        "website": "https://windsurf.com/", "logo": _favicon("codeium.com"),
        "exes": (), "folders": (), "extension_tokens": ("codeium.codeium", "codeium"),
    },
    {
        "id": "bito", "name": "Bito AI", "vendor": "Bito",
        "kind": "Extensão VS Code",
        "description": "Assistente de código com chat, geração de testes, explicação e revisão usando múltiplos modelos.",
        "website": "https://bito.ai/", "logo": _favicon("bito.ai"),
        "exes": (), "folders": (), "extension_tokens": ("bito.bito", "bito"),
    },
    {
        "id": "askcodi", "name": "AskCodi", "vendor": "AskCodi",
        "kind": "Extensão VS Code",
        "description": "Assistente de código com chat, geração de código, documentação e testes para várias linguagens.",
        "website": "https://www.askcodi.com/", "logo": _favicon("askcodi.com"),
        "exes": (), "folders": (), "extension_tokens": ("askcodi",),
    },
    {
        "id": "sourcery", "name": "Sourcery", "vendor": "Sourcery",
        "kind": "Extensão VS Code",
        "description": "Assistente e revisor de código com foco em refatoração e sugestões automáticas, especialmente Python.",
        "website": "https://sourcery.ai/", "logo": _favicon("sourcery.ai"),
        "exes": (), "folders": (), "extension_tokens": ("sourcery",),
    },
    {
        "id": "intellicode", "name": "IntelliCode", "vendor": "Microsoft",
        "kind": "Extensão VS Code",
        "description": "Completions assistidas por IA da Microsoft integradas ao IntelliSense para várias linguagens.",
        "website": "https://marketplace.visualstudio.com/items?itemName=VisualStudioExptTeam.vscodeintellicode",
        "logo": _favicon("visualstudio.com"), "exes": (), "folders": (),
        "extension_tokens": ("visualstudioexptteam.vscodeintellicode",),
    },
    {
        "id": "ai-toolkit", "name": "AI Toolkit for VS Code", "vendor": "Microsoft",
        "kind": "Extensão VS Code",
        "description": "Kit da Microsoft para experimentar, testar e integrar modelos generativos e agentes em aplicações.",
        "website": "https://github.com/microsoft/vscode-ai-toolkit", "logo": _favicon("github.com"),
        "exes": (), "folders": (), "extension_tokens": ("ms-windows-ai-studio.windows-ai-studio",),
    },
    {
        "id": "aider", "name": "Aider", "vendor": "Aider",
        "kind": "Agente open source (extensão VS Code / CLI)",
        "description": "Agente de programação open source focado em edição de código no terminal, com extensão para VS Code.",
        "website": "https://aider.chat/", "logo": _favicon("github.com"),
        "exes": (), "folders": (), "extension_tokens": ("aider",),
        "cli_commands": ("aider",),
    },
    {
        "id": "sourcegraph-amp", "name": "Amp", "vendor": "Sourcegraph",
        "kind": "Extensão VS Code / agente",
        "description": "Agente de programação da Sourcegraph com foco em tarefas complexas e uso de modelos avançados.",
        "website": "https://ampcode.com/", "logo": _favicon("ampcode.com"),
        "exes": (), "folders": (), "extension_tokens": ("sourcegraph.amp", "ampcode"),
        "cli_commands": ("amp",),
    },
    {
        "id": "pieces", "name": "Pieces for Developers", "vendor": "Pieces",
        "kind": "Extensão VS Code",
        "description": "Assistente com memória de contexto, snippets e integração de IA para fluxo de desenvolvimento.",
        "website": "https://pieces.app/", "logo": _favicon("pieces.app"),
        "exes": (), "folders": (), "extension_tokens": ("pieces.pieces-vscode", "pieces"),
    },
    {
        "id": "coderabbit", "name": "CodeRabbit", "vendor": "CodeRabbit",
        "kind": "Extensão VS Code",
        "description": "Revisão de código com IA e sugestões automatizadas diretamente no editor e em pull requests.",
        "website": "https://www.coderabbit.ai/", "logo": _favicon("coderabbit.ai"),
        "exes": (), "folders": (), "extension_tokens": ("coderabbit",),
    },
    {
        "id": "goose", "name": "Goose", "vendor": "Block",
        "kind": "Agente open source (extensão VS Code / desktop)",
        "description": "Agente de programação open source da Block com automação de tarefas e integração via MCP.",
        "website": "https://block.github.io/goose/", "logo": _favicon("github.com"),
        "exes": ("goose.exe",), "folders": ("Goose",), "extension_tokens": ("block.goose", "goose"),
        "cli_commands": ("goose",),
    },
    {
        "id": "twinny", "name": "Twinny", "vendor": "Twinny",
        "kind": "Extensão VS Code (IA local)",
        "description": "Extensão open source de autocomplete e chat com IA usando modelos locais via Ollama ou servidores compatíveis.",
        "website": "https://github.com/twinnydotdev/twinny", "logo": _favicon("github.com"),
        "exes": (), "folders": (), "extension_tokens": ("twinny",),
    },
    {
        "id": "tongyi-lingma", "name": "Tongyi Lingma", "vendor": "Alibaba",
        "kind": "Extensão VS Code",
        "description": "Assistente de programação com IA da Alibaba com autocomplete, chat, testes e compreensão de repositório.",
        "website": "https://lingma.aliyun.com/", "logo": _favicon("aliyun.com"),
        "exes": (), "folders": (), "extension_tokens": ("alibabacloud.tongyi-lingma", "tongyi", "lingma"),
    },
])

AI_AGENT_APPS.extend([
    {
        "id": "opencode", "name": "OpenCode", "vendor": "OpenCode",
        "kind": "Agente de código CLI/TUI (open source)",
        "description": "Agente de programação open source para terminal com TUI, suporte a múltiplos modelos, MCP e sessões paralelas.",
        "website": "https://opencode.ai/", "logo": _favicon("opencode.ai"),
        "exes": ("opencode.exe",), "folders": ("opencode",), "extension_tokens": ("sst-dev.opencode", "opencode"),
        "cli_commands": ("opencode",),
        "opencode_config": True,
    },
    {
        "id": "hermes", "name": "Hermes Agent", "vendor": "Nous Research",
        "kind": "Agente CLI / automação (open source)",
        "description": "Agente de IA open source para terminal com memória, skills reutilizáveis, MCP, cron e integração com mensageria.",
        "website": "https://hermesagent.com/", "logo": _favicon("hermesagent.com"),
        "exes": ("hermes.exe",), "folders": ("hermes",), "extension_tokens": (),
        "cli_commands": ("hermes",),
    },
    {
        "id": "kimi", "name": "Kimi Code CLI", "vendor": "Moonshot AI",
        "kind": "Agente CLI open source",
        "description": "Agente de programação open source da Moonshot AI para terminal, com TUI, MCP, subagentes e modelos Kimi.",
        "website": "https://www.kimi.com/coding", "logo": _favicon("kimi.com"),
        "exes": ("kimi.exe",), "folders": (".kimi-code", "kimi"), "extension_tokens": ("moonshotai.kimi", "kimi"),
        "cli_commands": ("kimi", "kimi-code"),
    },
    {
        "id": "freebuff", "name": "Freebuff / Codebuff", "vendor": "Codebuff",
        "kind": "Agente desktop / CLI",
        "description": "Agente de programação desktop e CLI com edição de código e execução de tarefas; inclui a versão Freebuff.",
        "website": "https://freebuff.com/", "logo": _favicon("freebuff.com"),
        "exes": ("Freebuff.exe", "Codebuff.exe"), "folders": ("@codebufffreebuff-desktop", "Codebuff", "Freebuff"),
        "extension_tokens": (), "cli_commands": ("codebuff", "freebuff"),
    },
    {
        "id": "zed", "name": "Zed", "vendor": "Zed Industries",
        "kind": "Editor nativo com agentes de IA",
        "description": "Editor rápido em Rust com agente de IA integrado, suporte a ACP e colaboração em tempo real.",
        "website": "https://zed.dev/", "logo": _favicon("zed.dev"),
        "exes": ("Zed.exe",), "folders": ("Zed",), "extension_tokens": (),
        "cli_commands": ("zed",),
    },
    {
        "id": "qwen-code", "name": "Qwen Code", "vendor": "Qwen / Alibaba",
        "kind": "Agente CLI open source",
        "description": "Agente de programação open source baseado no Qwen para terminal, com suporte a múltiplos modelos e MCP.",
        "website": "https://github.com/QwenLM/qwen-code", "logo": _favicon("qwen.ai"),
        "exes": (), "folders": (), "extension_tokens": (),
        "cli_commands": ("qwen", "qwen-code"),
    },
    {
        "id": "crush", "name": "Crush", "vendor": "Charm",
        "kind": "Agente CLI open source",
        "description": "Agente de código para terminal feito em Go pela Charm, com TUI e suporte a múltiplos provedores.",
        "website": "https://github.com/charmbracelet/crush", "logo": _favicon("github.com"),
        "exes": (), "folders": (), "extension_tokens": (),
        "cli_commands": ("crush",),
    },
    {
        "id": "openhands", "name": "OpenHands", "vendor": "All Hands AI",
        "kind": "Agente open source (CLI/desktop)",
        "description": "Agente de desenvolvimento open source com execução de tarefas, sandbox e integração via CLI/interface web.",
        "website": "https://www.openhands.dev/", "logo": _favicon("openhands.dev"),
        "exes": (), "folders": (), "extension_tokens": (),
        "cli_commands": ("openhands",),
    },
    {
        "id": "factory-droid", "name": "Factory Droid", "vendor": "Factory",
        "kind": "Agente CLI/desktop",
        "description": "Agente de programação autônomo da Factory para terminal e IDE, com execução de tarefas e ferramentas.",
        "website": "https://factory.com/", "logo": _favicon("factory.ai"),
        "exes": ("Droid.exe", "Factory.exe"), "folders": ("Factory", "Droid"), "extension_tokens": (),
        "cli_commands": ("droid", "factory"),
    },
    {
        "id": "devin", "name": "Devin", "vendor": "Cognition",
        "kind": "Agente de software (desktop/CLI/cloud)",
        "description": "Agente de engenharia de software da Cognition com ambiente próprio e execução de tarefas ponta a ponta.",
        "website": "https://devin.ai/", "logo": _favicon("devin.ai"),
        "exes": ("Devin.exe",), "folders": ("Devin",), "extension_tokens": (),
        "cli_commands": ("devin",),
    },
    {
        "id": "warp", "name": "Warp", "vendor": "Warp",
        "kind": "Terminal agêntico",
        "description": "Terminal moderno com agentes de IA, fluxos de comando e automação para desenvolvimento.",
        "website": "https://www.warp.dev/", "logo": _favicon("warp.dev"),
        "exes": ("Warp.exe",), "folders": ("Warp",), "extension_tokens": (),
        "cli_commands": ("warp",),
    },
    {
        "id": "gptme", "name": "gptme", "vendor": "gptme",
        "kind": "Agente CLI open source",
        "description": "Agente de terminal open source para programar, executar ferramentas e automatizar tarefas com LLMs.",
        "website": "https://gptme.org/", "logo": _favicon("gptme.org"),
        "exes": (), "folders": (), "extension_tokens": (),
        "cli_commands": ("gptme",),
    },
    {
        "id": "ra-aid", "name": "RA.Aid", "vendor": "RA.Aid",
        "kind": "Agente CLI open source",
        "description": "Agente de pesquisa e programação autônomo para terminal com planejamento e execução de tarefas.",
        "website": "https://www.ra-aid.ai/", "logo": _favicon("docs.ra-aid.ai"),
        "exes": (), "folders": (), "extension_tokens": (),
        "cli_commands": ("ra-aid",),
    },
])

AI_AGENT_APPS.extend([
    {
        "id": "cua", "name": "Cua", "vendor": "Cua AI",
        "kind": "Agente de computer use (open source)",
        "description": "Agente open source para controlar o computador, navegador e aplicativos com modelos de IA.",
        "website": "https://github.com/trycua/cua", "logo": _favicon("cua.ai"),
        "exes": ("cua.exe", "cua-driver.exe"), "folders": ("Cua", "cua-driver"),
        "extra_paths": (
            r"%LOCALAPPDATA%\Programs\Cua\cua-driver\bin\cua-driver.exe",
            r"~\.cua-driver\packages\current\cua-driver.exe",
        ),
        "extension_tokens": (), "cli_commands": ("cua", "cua-driver"),
        "config_path": r"~\.cua-driver\config.json",
    },
    {
        "id": "ollama", "name": "Ollama", "vendor": "Ollama",
        "kind": "Runtime local de modelos de IA",
        "description": "Executa modelos de linguagem localmente no computador para uso em agentes e editores compatíveis.",
        "website": "https://ollama.com/", "logo": _favicon("ollama.com"),
        "exes": ("ollama app.exe", "ollama.exe"), "folders": ("Ollama",),
        "extension_tokens": (), "cli_commands": ("ollama",),
        "config_path": r"~\.ollama\config.json",
    },
    {
        "id": "comfyui", "name": "ComfyUI", "vendor": "Comfy Org",
        "kind": "Estúdio de IA generativa (imagem/vídeo)",
        "description": "Interface baseada em nós para geração de imagens e vídeos com modelos locais; inclui o Comfy Desktop.",
        "website": "https://www.comfy.org/", "logo": _favicon("comfy.org"),
        "exes": ("Comfy Desktop.exe", "ComfyUI.exe"), "folders": ("Comfy Desktop", "ComfyUI"),
        "extra_paths": (r"%LOCALAPPDATA%\Programs\Comfy Desktop\Comfy Desktop.exe",),
        "extension_tokens": (), "cli_commands": ("comfy", "comfyui"),
        "config_path": r"%APPDATA%\ComfyUI\models",
    },
    {
        "id": "invoke", "name": "Invoke Community Edition", "vendor": "Invoke AI",
        "kind": "Estúdio de IA generativa (imagem)",
        "description": "Aplicativo desktop open source para geração e edição de imagens com modelos locais.",
        "website": "https://www.invoke.com/", "logo": _favicon("invoke.com"),
        "exes": ("Invoke Community Edition.exe",), "folders": ("invoke-community-edition", "Invoke Community Edition"),
        "extension_tokens": (), "cli_commands": (),
        "config_path": r"%APPDATA%\Invoke Community Edition\config.json",
    },
])

AI_AGENT_APPS.append({
    "id": "locally-uncensored", "name": "Locally Uncensored", "vendor": "PurpleDoubleD",
    "kind": "Estúdio local de IA (chat, imagens, vídeo e agente)",
    "description": "Aplicativo desktop open source com chat local, agente de código, geração de imagens/vídeo, MCP e API local OpenAI-compatível.",
    "website": "https://locallyuncensored.com/", "logo": _favicon("locallyuncensored.com"),
    "exes": ("Locally Uncensored.exe", "LocallyUncensored.exe", "locally-uncensored.exe"),
    "folders": ("Locally Uncensored", "locally-uncensored", "LocallyUncensored"),
    "extension_tokens": (), "cli_commands": (),
})

AI_AGENT_APPS.append({
    "id": "nvidia-noca", "name": "NVIDIA NOCA", "vendor": "NVIDIA",
    "kind": "Agente de computer use (CLI + sandbox)",
    "description": "Toolkit experimental da NVIDIA para executar agentes de IA em desktops, navegadores e terminais isolados, com aprovações, auditoria e MCP.",
    "website": "https://github.com/NVIDIA/NOCA", "logo": _favicon("nvidia.com"),
    "exes": ("noca.exe", "noca"), "folders": ("NOCA", "noca"),
    "extension_tokens": (), "cli_commands": ("noca",),
})

AI_APP_CONFIG_PATHS: dict[str, str] = {
    "antigravity": r"~\.gemini\antigravity\custom_models.json",
    "workbuddy": r"~\.workbuddy-ai\models.json",
    "claude-code": r"~\.claude\settings.json",
    "opencode": r"~\.config\opencode\opencode.jsonc",
    "hermes": r"%APPDATA%\Hermes\active-profile.json",
    "kimi": r"~\.kimi-code\config.toml",
    "freebuff": r"%APPDATA%\Freebuff\Preferences",
    "zed": r"%APPDATA%\Zed\settings.json",
    "cua": r"~\.cua-driver\config.json",
    "ollama": r"~\.ollama\config.json",
    "comfyui": r"%APPDATA%\ComfyUI\models",
    "invoke": r"%APPDATA%\Invoke Community Edition\config.json",
    "cursor": r"%APPDATA%\Cursor\User\settings.json",
    "windsurf": r"%APPDATA%\Windsurf\User\settings.json",
    "trae": r"%APPDATA%\Trae\User\settings.json",
    "kiro": r"%APPDATA%\Kiro\User\settings.json",
    "qoder": r"%APPDATA%\Qoder\User\settings.json",
    "codebuddy": r"~\.codebuddy\models.json",
    "vscode": r"%APPDATA%\Code\User\settings.json",
    "vscodium": r"%APPDATA%\VSCodium\User\settings.json",
    "pearai": r"%APPDATA%\PearAI\User\settings.json",
    "positron": r"%APPDATA%\Positron\User\settings.json",
    "comate": r"%APPDATA%\Comate\User\settings.json",
}

# Nota de qualidade de 1 (fraco) a 5 (excelente) para cada agente/editor.
AI_APP_RATINGS: dict[str, int] = {
    "antigravity": 5, "workbuddy": 4, "codebuddy": 4, "cursor": 5, "windsurf": 4,
    "trae": 4, "kiro": 4, "qoder": 4, "void": 3, "pearai": 3, "positron": 3,
    "comate": 3, "vscode": 5, "vscode-insiders": 4, "vscodium": 4,
    "github-copilot": 5, "gemini-code-assist": 4, "claude-code": 5, "codex": 5,
    "cline": 4, "kilo-code": 4, "continue": 4, "roo-code": 3, "amazon-q": 3,
    "augment": 4, "cody": 3, "tabnine": 3, "qodo": 3, "codegpt": 3,
    "blackbox": 3, "tabby": 3, "refact": 3, "codegeex": 3,
    "firebase-studio": 4, "theia-ide": 3, "code-server": 4, "gitpod": 3,
    "github-codespaces": 4, "eclipse-che": 3, "openshift-dev-spaces": 3,
    "codeium": 3, "bito": 3, "askcodi": 2, "sourcery": 3, "intellicode": 3,
    "ai-toolkit": 3, "aider": 4, "sourcegraph-amp": 4, "pieces": 3,
    "coderabbit": 3, "goose": 3, "twinny": 3, "tongyi-lingma": 3,
    "opencode": 5, "hermes": 5, "kimi": 5, "freebuff": 4, "zed": 4,
    "qwen-code": 4, "crush": 4, "openhands": 4, "factory-droid": 5,
    "devin": 5, "warp": 4, "gptme": 3, "ra-aid": 3,
    "cua": 4, "ollama": 4, "comfyui": 4, "invoke": 3,
    "locally-uncensored": 4,
    "nvidia-noca": 4,
}

RATING_LABELS = {
    5: "excelente", 4: "muito bom", 3: "bom", 2: "regular", 1: "fraco",
}

# A aba mostra somente agentes/editores que sao forks do VS Code / Code OSS.
VSCODE_FORK_IDS = {
    "antigravity", "workbuddy", "codebuddy", "cursor", "windsurf", "trae",
    "kiro", "qoder", "void", "pearai", "positron", "comate",
}

def _installed_extension_dirs() -> list[tuple[str, str]]:
    """Lista pastas de extensoes instaladas nos principais editores compativeis com VS Code."""
    home = Path.home()
    base_names = (
        ".vscode", ".vscode-insiders", ".cursor", ".windsurf", ".trae", ".trae-cn", ".kiro",
        ".qoder", ".codebuddy", ".codebuddy-ai", ".void", ".pearai", ".positron",
        ".antigravity-ide", ".workbuddy-ai", ".workbuddy", ".comate", ".codium",
    )
    found: list[tuple[str, str]] = []
    for name in base_names:
        ext_dir = home / name / "extensions"
        if not ext_dir.is_dir():
            continue
        try:
            for child in ext_dir.iterdir():
                if child.is_dir():
                    found.append((child.name.lower(), str(child)))
        except OSError:
            continue
    return found

def _cli_candidates(command: str) -> list[Path]:
    home = Path(os.path.expanduser("~"))
    local = Path(os.environ.get("LOCALAPPDATA", ""))
    appdata = Path(os.environ.get("APPDATA", ""))
    names = [command]
    if os.name == "nt":
        names = [command + ".exe", command + ".cmd", command + ".bat", command + ".ps1", command]
    dirs = [home / ".local" / "bin", appdata / "npm", local / "Programs" / command, local / "Programs" / "bin"]
    return [d / n for d in dirs if str(d) for n in names]

def _detect_extra_path(app: dict) -> str:
    for raw in tuple(app.get("extra_paths") or ()):
        try:
            cand = Path(os.path.expandvars(os.path.expanduser(str(raw))))
            if cand.is_file():
                return str(cand)
        except Exception:
            pass
    return ""

def _detect_ai_app(app: dict, extensions: list[tuple[str, str]]) -> tuple[str, str]:
    exes = tuple(app.get("exes") or ())
    folders = tuple(app.get("folders") or ())
    if exes and folders:
        for cand in _exe_candidates(folders, exes):
            if cand.is_file():
                return str(cand), "app"
    extra = _detect_extra_path(app)
    if extra:
        return extra, "app"
    for command in tuple(app.get("cli_commands") or ()):
        try:
            found = shutil.which(command)
            if found and Path(found).is_file():
                return str(Path(found)), "CLI"
        except Exception:
            pass
        for cand in _cli_candidates(command):
            if cand.is_file():
                return str(cand), "CLI"
    if app.get("workbuddy_config") and _workbuddy_detected():
        return str(_workbuddy_models_path()), "config"
    if app.get("opencode_config") and _opencode_detected():
        return str(_opencode_config_path()), "config"
    tokens = tuple(str(t).lower() for t in (app.get("extension_tokens") or ()))
    if tokens:
        for name, path in extensions:
            if any(tok in name for tok in tokens):
                return path, "extensão"
    return "", ""

_MARKETPLACE_CATALOG_PATH = Path(__file__).resolve().with_name("ai_agents_marketplace.json")
_MARKETPLACE_CACHE: list[dict] | None = None

def _marketplace_agents() -> list[dict]:
    global _MARKETPLACE_CACHE
    if _MARKETPLACE_CACHE is not None:
        return _MARKETPLACE_CACHE
    out: list[dict] = []
    try:
        raw = json.loads(_MARKETPLACE_CATALOG_PATH.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            out = [x for x in raw if isinstance(x, dict) and x.get("id") and x.get("name")]
    except Exception:
        out = []
    _MARKETPLACE_CACHE = out
    return out

def ai_apps_state() -> list[dict]:
    extensions = _installed_extension_dirs()
    catalog = list(AI_AGENT_APPS) + _marketplace_agents()
    apps: list[dict] = []
    for idx, app in enumerate(catalog):
        path, source = _detect_ai_app(app, extensions)
        rating = int(app.get("rating") or AI_APP_RATINGS.get(app["id"], 3))
        rating = max(1, min(5, rating))
        cfg_raw = app.get("config_path") or AI_APP_CONFIG_PATHS.get(app["id"], "")
        cfg_path = ""
        if cfg_raw:
            try:
                cfg_path = str(Path(os.path.expandvars(os.path.expanduser(str(cfg_raw)))))
            except Exception:
                cfg_path = str(cfg_raw)
        apps.append({
            "id": app["id"], "name": app["name"], "vendor": app.get("vendor", ""),
            "kind": app.get("kind", ""), "description": app.get("description", ""),
            "website": app.get("website", ""), "logo": app.get("logo", ""),
            "rating": rating,
            "rating_label": app.get("rating_label") or RATING_LABELS.get(rating, "bom"),
            "config_path": cfg_path,
            "integrated": bool(
                path and (
                    app["id"] in ("antigravity", "workbuddy")
                    or (app["id"] == "kimi" and _kimi_integrated())
                    or (app["id"] == "opencode" and _opencode_integrated())
                )
            ),
            "detected": bool(path), "detected_path": path, "detected_source": source,
            "_order": idx,
        })
    apps.sort(key=lambda a: (0 if a["detected"] else 1, a["_order"]))
    for app in apps:
        app.pop("_order", None)
    return apps

# ---------------------------------------------------------------------------
# WorkBuddyAI: ~/.workbuddy-ai/models.json
# ---------------------------------------------------------------------------
def _workbuddy_dir() -> Path:
    override = os.environ.get("ANTIGRAVITY_WORKBUDDY_DIR", "").strip()
    if override:
        return Path(override)
    return Path(os.path.expanduser("~")) / ".workbuddy-ai"

def _workbuddy_models_path() -> Path:
    return _workbuddy_dir() / "models.json"

def _workbuddy_detected() -> bool:
    """Detecta o WorkBuddy pela pasta de configuracao ou pelo executavel instalado."""
    try:
        if _workbuddy_dir().is_dir() or _workbuddy_models_path().exists():
            return True
    except OSError:
        pass
    for cand in _exe_candidates(("WorkBuddyAI",), ("WorkBuddyAI.exe",)):
        if cand.is_file():
            return True
    return False

def _is_managed_workbuddy_entry(m: object, gateway_chat_url: str | None = None) -> bool:
    """Entrada criada pelo plugin (gateway local), que pode ser recriada pela sincronizacao."""
    if not isinstance(m, dict):
        return False
    url = str(m.get("url") or "").strip().rstrip("/")
    gw = (gateway_chat_url or _gateway_chat_url()).rstrip("/")
    if url == gw:
        return True
    if re.match(r"^http://(127\.0\.0\.1|localhost):\d+/v1/chat/completions$", url):
        return str(m.get("apiKey") or "") == "none" and str(m.get("vendor") or "") == "Custom"
    return False

def _write_workbuddy_models(items: list[dict]) -> None:
    path = _workbuddy_models_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        try:
            backup = path.with_name(path.name + ".bak-" + datetime.datetime.now().strftime("%Y%m%d-%H%M%S"))
            shutil.copyfile(path, backup)
        except Exception:
            pass
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)

def _gateway_base() -> str:
    return "http://127.0.0.1:%d/v1" % proxy_manager.get_web_port()

def _gateway_chat_url() -> str:
    return _gateway_base() + "/chat/completions"

def _read_workbuddy_models() -> list[dict]:
    p = _workbuddy_models_path()
    if not p.exists():
        return []
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        return raw if isinstance(raw, list) else []
    except Exception:
        return []

def workbuddy_state() -> dict:
    detected = _workbuddy_detected()
    file_models = _read_workbuddy_models()
    gw = _gateway_chat_url()
    in_file = {str(m.get("id") or "") for m in file_models if isinstance(m, dict) and str(m.get("url") or "").rstrip("/") == gw.rstrip("/")}
    out_models = []
    for m in providers.list_gateway_models():
        ext = m["external_model_id"]
        caps = [str(c).lower() for c in (m.get("capabilities") or [])]
        out_models.append({
            "id": m["id"], "external_model_id": ext,
            "display_name": m.get("display_name") or ext,
            "provider_id": m.get("provider_id"), "provider_name": m.get("provider_name") or m.get("provider_id"),
            "context_window": m.get("context_window"), "capabilities": m.get("capabilities") or [],
            "in_workbuddy": ext in in_file,
        })
    return {
        "detected": detected,
        "config_path": str(_workbuddy_models_path()),
        "gateway_base": _gateway_base(),
        "in_file_count": len(in_file),
        "models": out_models,
    }

def _wb_entry(m: dict, gateway_chat_url: str | None = None) -> dict:
    caps = [str(c).lower() for c in (m.get("capabilities") or [])]
    thinking_enabled = bool("reasoning" in caps or "thinking" in caps)
    entry = {
        "id": m["external_model_id"],
        "name": m.get("display_name") or m["external_model_id"],
        "vendor": "Custom",
        "url": gateway_chat_url or _gateway_chat_url(),
        "apiKey": "none",
        "maxInputTokens": int(m.get("context_window") or 131072),
        "maxOutputTokens": int(m.get("output_limit") or 32768),
        "temperature": 0.2,
        "supportsToolCall": True,
        "supportsImages": bool("vision" in caps or "image" in caps),
        "supportsReasoning": thinking_enabled,
        "onlyReasoning": False,
        "useCustomProtocol": False,
    }
    if thinking_enabled:
        entry["reasoning"] = {
            "defaultEffort": "medium",
            "supportedEfforts": ["low", "medium", "high"],
            "canDisableThinking": True,
        }
    return entry

def sync_workbuddy_from_antigravity() -> dict:
    """Replica os modelos selecionados em 'Modelos no Antigravity' no models.json do WorkBuddyAI.

    Preserva todas as entradas pessoais que nao usam o gateway local do plugin e
    substitui apenas as entradas gerenciadas pelo plugin.
    """
    if not _workbuddy_detected():
        return {"ok": True, "skipped": True, "reason": "workbuddy_not_detected", "managed": 0, "total": 0}
    gateway = {m["id"]: m for m in providers.list_gateway_models()}
    state = providers.list_antigravity_models_state()
    selected: list[dict] = []
    seen_ext: set[str] = set()
    for item in state.get("models") or []:
        if not item.get("effective_in_antigravity") or not item.get("chat_compatible"):
            continue
        gw_model = gateway.get(item.get("id"))
        if not gw_model:
            continue
        ext = str(gw_model.get("external_model_id") or "").strip()
        if not ext or ext in seen_ext:
            continue
        seen_ext.add(ext)
        selected.append(gw_model)
    path = _workbuddy_models_path()
    current = _read_workbuddy_models() if path.exists() else []
    # Resolve a URL do gateway uma unica vez: a leitura do ajuste no banco custa ~16ms
    # e era repetida por entrada (centenas/milhares de vezes), travando a remocao/edicao.
    gw_chat = _gateway_chat_url()
    unmanaged = [m for m in current if isinstance(m, dict) and not _is_managed_workbuddy_entry(m, gw_chat)]
    managed_before = sum(1 for m in current if _is_managed_workbuddy_entry(m, gw_chat))
    managed_entries = [_wb_entry(m, gw_chat) for m in selected]
    merged = unmanaged + managed_entries
    changed = merged != current
    if changed:
        _write_workbuddy_models(merged)
    return {
        "ok": True, "skipped": False, "changed": changed,
        "managed": len(managed_entries), "managed_before": managed_before,
        "total": len(merged), "config_path": str(path),
    }

KIMI_BLOCK_BEGIN = "# BEGIN ANTIGRAVITY CANALQB GATEWAY"
KIMI_BLOCK_END = "# END ANTIGRAVITY CANALQB GATEWAY"

def _kimi_config_path() -> Path:
    return Path(os.path.expanduser("~")) / ".kimi-code" / "config.toml"

def _kimi_integrated() -> bool:
    try:
        p = _kimi_config_path()
        return p.is_file() and KIMI_BLOCK_BEGIN in p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False

def sync_kimi_from_antigravity() -> dict:
    """Adiciona/atualiza um provedor OpenAI-compativel do gateway local no config do Kimi Code CLI."""
    kimi_app = next((a for a in AI_AGENT_APPS if a["id"] == "kimi"), None)
    if not kimi_app:
        return {"ok": True, "skipped": True, "reason": "kimi_catalog_missing"}
    detected_path, _ = _detect_ai_app(kimi_app, [])
    if not detected_path:
        return {"ok": True, "skipped": True, "reason": "kimi_not_detected"}
    gateway = {m["id"]: m for m in providers.list_gateway_models()}
    state = providers.list_antigravity_models_state()
    selected: list[dict] = []
    seen: set[str] = set()
    for item in state.get("models") or []:
        if not item.get("effective_in_antigravity") or not item.get("chat_compatible"):
            continue
        gm = gateway.get(item.get("id"))
        if not gm:
            continue
        ext = str(gm.get("external_model_id") or "").strip()
        if not ext or ext in seen:
            continue
        seen.add(ext)
        selected.append(gm)
    path = _kimi_config_path()
    original = path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""
    pattern = re.compile(re.escape(KIMI_BLOCK_BEGIN) + r".*?" + re.escape(KIMI_BLOCK_END) + r"\n?", re.S)
    base_text = pattern.sub("", original).rstrip() + "\n"
    def q(v: object) -> str:
        return json.dumps(str(v), ensure_ascii=False)
    lines = [
        KIMI_BLOCK_BEGIN,
        "[providers.antigravity-canalqb]",
        'type = "openai"',
        'base_url = %s' % q(_gateway_base()),
        'api_key = "none"',
        "",
    ]
    for gm in selected:
        ext = str(gm.get("external_model_id") or "")
        key = "canalqb/" + ext
        lines += [
            "[models.%s]" % q(key),
            'provider = "antigravity-canalqb"',
            "model = %s" % q(ext),
            "display_name = %s" % q(gm.get("display_name") or ext),
            "max_context_size = %d" % int(gm.get("context_window") or 131072),
            'capabilities = ["tool_use"]',
            "",
        ]
    lines.append(KIMI_BLOCK_END)
    new_text = base_text + "\n".join(lines) + "\n"
    if new_text == original:
        return {"ok": True, "skipped": False, "changed": False, "models": len(selected), "config_path": str(path)}
    try:
        if tomllib is None:
            raise RuntimeError("tomllib indisponivel")
        old_obj = tomllib.loads(original) if original.strip() else {}
        new_obj = tomllib.loads(new_text)
        if not isinstance(new_obj, dict):
            raise ValueError("TOML invalido")
    except Exception as exc:
        return {"ok": False, "skipped": False, "error": "TOML invalido: %s" % type(exc).__name__}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            backup = path.with_name(path.name + ".bak-" + datetime.datetime.now().strftime("%Y%m%d-%H%M%S"))
            shutil.copyfile(path, backup)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(new_text, encoding="utf-8")
        os.replace(tmp, path)
    except Exception as exc:
        return {"ok": False, "skipped": False, "error": type(exc).__name__}
    return {"ok": True, "skipped": False, "changed": True, "models": len(selected), "config_path": str(path)}

def set_workbuddy_models(model_ids: list[str], add: bool) -> dict:
    ids = [str(x).strip() for x in (model_ids or []) if str(x).strip()]
    if not ids:
        return {"ok": True, "updated": 0, "total": 0}
    path = _workbuddy_models_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    current = _read_workbuddy_models()
    gw = _gateway_chat_url().rstrip("/")
    if path.exists():
        try:
            backup = path.with_name(path.name + ".bak-" + datetime.datetime.now().strftime("%Y%m%d-%H%M%S"))
            shutil.copyfile(path, backup)
        except Exception:
            pass
    all_models = providers.list_gateway_models()
    by_ext = {m["external_model_id"]: m for m in all_models}
    by_id = {m["id"]: m for m in all_models}
    if not add:
        remove_ids = set()
        for ref in ids:
            if ref in by_ext:
                remove_ids.add(by_ext[ref]["external_model_id"])
            elif ref in by_id:
                remove_ids.add(by_id[ref]["external_model_id"])
            else:
                remove_ids.add(ref)
        keep = [m for m in current if not (isinstance(m, dict) and str(m.get("id") or "") in remove_ids and str(m.get("url") or "").rstrip("/") == gw)]
        updated = len(current) - len(keep)
        path.write_text(json.dumps(keep, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return {"ok": True, "updated": updated, "total": len(keep)}
    added = 0
    result = [m for m in current if isinstance(m, dict)]
    for ref in ids:
        m = by_ext.get(ref) or by_id.get(ref)
        if not m:
            continue
        entry = _wb_entry(m, gw)
        result = [x for x in result if not (isinstance(x, dict) and str(x.get("id") or "") == entry["id"] and str(x.get("url") or "").rstrip("/") == gw)]
        result.append(entry)
        added += 1
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"ok": True, "updated": added, "total": len(result)}

def _opencode_config_path() -> Path:
    from . import opencode_integration
    return opencode_integration.config_path()

def _opencode_detected() -> bool:
    from . import opencode_integration
    return opencode_integration.detected()

def _opencode_integrated() -> bool:
    from . import opencode_integration
    return opencode_integration.is_integrated()

def opencode_state() -> dict:
    from . import opencode_integration
    return opencode_integration.state()

def sync_opencode_from_antigravity(repair_only: bool = False, origin: str = "sync") -> dict:
    """Corrige o opencode.jsonc e grava o provedor do gateway local com os modelos liberados."""
    from . import opencode_integration
    return opencode_integration.sync_from_antigravity(repair_only=repair_only, origin=origin)

def editors_state() -> dict:
    apps = detect_editors()
    wb = workbuddy_state()
    return {"editors": apps, "workbuddy": wb, "opencode": opencode_state(),
            "gateway_base": _gateway_base(), "ai_apps": ai_apps_state()}
