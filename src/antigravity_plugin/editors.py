"""Integracao com WorkBuddyAI e editores VSCode-style instalados no computador."""
from __future__ import annotations

import datetime
import json
import os
import shutil
from pathlib import Path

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
# WorkBuddyAI: ~/.workbuddy-ai/models.json
# ---------------------------------------------------------------------------
def _workbuddy_dir() -> Path:
    return Path(os.path.expanduser("~")) / ".workbuddy-ai"

def _workbuddy_models_path() -> Path:
    return _workbuddy_dir() / "models.json"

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
    detected = (Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "WorkBuddyAI" / "WorkBuddyAI.exe").is_file()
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

def _wb_entry(m: dict) -> dict:
    caps = [str(c).lower() for c in (m.get("capabilities") or [])]
    thinking_enabled = False
    return {
        "id": m["external_model_id"],
        "name": m.get("display_name") or m["external_model_id"],
        "vendor": "Custom",
        "url": _gateway_chat_url(),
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
        entry = _wb_entry(m)
        result = [x for x in result if not (isinstance(x, dict) and str(x.get("id") or "") == entry["id"] and str(x.get("url") or "").rstrip("/") == gw)]
        result.append(entry)
        added += 1
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"ok": True, "updated": added, "total": len(result)}

def editors_state() -> dict:
    apps = detect_editors()
    wb = workbuddy_state()
    return {"editors": apps, "workbuddy": wb, "gateway_base": _gateway_base()}
