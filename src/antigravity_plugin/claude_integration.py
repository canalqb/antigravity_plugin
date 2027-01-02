"""Integracao automatica e portatil do Claude (CLI e Desktop) ao gateway local.

So altera perfis que ja usam gateway/3P (ou o Claude Code CLI quando presente),
sempre com backup, sem gravar segredos e gerando o mapa de modelos a partir do
catalogo real da maquina. Nao cria perfil artificial nem sequestra um Claude
que esteja apenas logado na conta normal.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any

from . import db, providers, proxy_manager

GATEWAY = "http://127.0.0.1:%d"
PLACEHOLDER_KEY = "antigravity-local"
MAX_MODELS = 15
MAX_PER_PROVIDER = 2

DEFAULT_ANTHROPIC_NAMES = [
    "claude-opus-5-6", "claude-opus-5-5", "claude-opus-5",
    "claude-opus-4-8", "claude-opus-4-7", "claude-opus-4-6",
    "claude-sonnet-5-6", "claude-sonnet-5-5", "claude-sonnet-5", "claude-sonnet-4-6",
    "claude-haiku-5-5", "claude-haiku-4-5-20251001",
    "claude-fable-5-2", "claude-fable-5-1", "claude-fable-5",
]

_EXCLUDED = (
    ":batch", "-batch", "embed", "tts", "audio", "transcribe", "rerank",
    "guard", "safety", "parse", "image", "video", "veo", "pii", "thinking-disabled",
)


def _stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def _backup(path: Path) -> str:
    dst = str(path) + ".bak-claude-" + _stamp()
    shutil.copy2(path, dst)
    return dst


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _family(ext: str) -> str:
    low = ext.lower()
    low = low.split(":")[0] if low.endswith(":free") else low
    return low.replace("--thinking-disabled", "")


def _desktop_root() -> Path | None:
    for base in (
        os.path.expandvars(r"%LOCALAPPDATA%\Claude-3p"),
        os.path.expandvars(r"%APPDATA%\Claude"),
    ):
        if (Path(base) / "configLibrary").is_dir():
            return Path(base)
    return None


def anthropic_names(desktop_root: Path | None = None) -> list[str]:
    """Nomes validos do catalogo Anthropic do Claude Desktop (com fallback)."""
    root = desktop_root or _desktop_root()
    if root:
        cat = root / "model-catalog" / "catalog.json"
        try:
            data = json.loads(cat.read_text(encoding="utf-8"))
            sets: list[list[str]] = []
            for surface in ("chat", "cowork", "cc", "ccr", "ccd"):
                cfg = (data.get("surfaces") or {}).get(surface) or {}
                selectors = cfg.get("model_selector_config") or []
                if not selectors:
                    continue
                ids = [m.get("id") for m in (selectors[0].get("models") or []) if isinstance(m, dict) and m.get("id")]
                if ids:
                    sets.append(ids)
            if sets:
                common = set(sets[0])
                for s in sets[1:]:
                    common &= set(s)
                ordered = [n for n in sets[0] if n in common]
                if len(ordered) >= 3:
                    return ordered
        except Exception:
            pass
    return list(DEFAULT_ANTHROPIC_NAMES)


def detect_desktop_profile() -> tuple[Path, Path, dict] | None:
    """Retorna (config.json, _meta.json, cfg) somente para perfis 3P/gateway existentes."""
    root = _desktop_root()
    if not root:
        return None
    lib = root / "configLibrary"
    meta_path = lib / "_meta.json"
    candidates: list[Path] = []
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        applied = meta.get("appliedId")
        if applied:
            p = lib / (str(applied) + ".json")
            if p.is_file():
                candidates.append(p)
    except Exception:
        meta = {}
    candidates.extend(sorted(lib.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True))
    seen: set[str] = set()
    for path in candidates:
        if path.name in seen or path.name == "_meta.json" or ".bak-" in path.name:
            continue
        seen.add(path.name)
        try:
            cfg = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        is_3p = (
            bool(cfg.get("inferenceGatewayBaseUrl"))
            or str(cfg.get("inferenceProvider") or "") == "gateway"
            or any("ccr-" in str(m.get("name") or "") for m in (cfg.get("inferenceModels") or [])
                   if isinstance(m, dict))
        )
        if is_3p and isinstance(cfg, dict):
            return path, meta_path, cfg
    return None


def detect_cli_settings() -> Path | None:
    path = Path(os.path.expandvars(r"%USERPROFILE%\.claude\settings.json"))
    return path if path.is_file() else None


def _validate_candidate(ext: str, base_url: str, timeout: float) -> tuple[str, bool]:
    body = json.dumps({"model": ext, "max_tokens": 1, "messages": [{"role": "user", "content": "ok"}]}).encode("utf-8")
    req = urllib.request.Request(base_url + "/v1/chat/completions", data=body,
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return ext, 200 <= r.status < 300
    except Exception:
        return ext, False


def build_catalog(limit: int = MAX_MODELS, validate: bool = True, timeout: float = 12.0,
                  desktop_root: Path | None = None) -> tuple[dict[str, str], list[dict], bool]:
    """Escolhe ate `limit` modelos unicos e diversificados do gateway."""
    names = anthropic_names(desktop_root)[:limit]
    by_ext = {m.get("external_model_id"): m for m in providers.list_gateway_models() if m.get("external_model_id")}
    candidates: list[str] = []
    seen_fam: set[str] = set()
    per_provider: dict[str, int] = {}
    for ext, m in sorted(by_ext.items()):
        low = ext.lower()
        if any(x in low for x in _EXCLUDED):
            continue
        fam = _family(ext)
        if fam in seen_fam:
            continue
        prov = m.get("provider_name") or m.get("provider_id") or ""
        if per_provider.get(prov, 0) >= MAX_PER_PROVIDER:
            continue
        seen_fam.add(fam)
        per_provider[prov] = per_provider.get(prov, 0) + 1
        candidates.append(ext)

    base_url = GATEWAY % proxy_manager.get_web_port()
    validated = False
    chosen: list[str] = []
    if validate:
        with ThreadPoolExecutor(max_workers=3) as pool:
            for ext, ok in pool.map(lambda e: _validate_candidate(e, base_url, timeout), candidates):
                if ok:
                    chosen.append(ext)
                    validated = True
                    if len(chosen) >= limit:
                        break
    if len(chosen) < limit:
        for ext in candidates:
            if ext not in chosen:
                chosen.append(ext)
                if len(chosen) >= limit:
                    break

    chosen = chosen[:len(names)]
    route_map = dict(zip(names, chosen))
    entries = []
    for name, ext in route_map.items():
        m = by_ext.get(ext) or {}
        provider = m.get("provider_name") or m.get("provider_id") or "Gateway"
        display = m.get("display_name") or ext
        entries.append({"name": name, "labelOverride": "%s - %s" % (provider, display)})
    entries.sort(key=lambda e: (e.get("labelOverride") or e["name"]).casefold())
    return route_map, entries, validated


def _restart_desktop_app() -> dict:
    if os.name != "nt":
        return {"ok": False, "reason": "nao-Windows"}
    try:
        ps = (
            "Get-CimInstance Win32_Process | Where-Object { $_.Name -eq 'claude.exe' "
            "and $_.ExecutablePath -like 'C:\\Program Files\\WindowsApps\\Claude_*' }"
        )
        raw = subprocess.check_output(["powershell.exe", "-NoProfile", "-Command", ps],
                                      stderr=subprocess.DEVNULL, timeout=15).decode("utf-8", "replace")
        targets: list[tuple[int, str]] = []
        for line in raw.splitlines():
            line = line.strip()
            if not line or "ProcessId" in line or "---" in line:
                continue
            parts = line.split()
            if parts and parts[0].isdigit():
                targets.append((int(parts[0]), ""))
        if not targets:
            return {"ok": True, "restarted": False, "reason": "app-nao-rodando"}
        for pid, _ in targets:
            subprocess.run(["taskkill.exe", "/F", "/T", "/PID", str(pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
        exe = r"C:\Program Files\WindowsApps\Claude_20.3155.1.0_x64__pzs8sxrjxfjjc\app\Claude.exe"
        if not Path(exe).exists():
            found = list(Path(r"C:\Program Files\WindowsApps").glob("Claude_*/app/Claude.exe"))
            if found:
                exe = str(sorted(found)[-1])
        subprocess.Popen([exe], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return {"ok": True, "restarted": True, "killed": len(targets)}
    except Exception as exc:
        return {"ok": False, "reason": type(exc).__name__}


def register_mcp(restart_app: bool = True) -> dict:
    """Registra o MCP local do gateway no Claude Desktop (Windows padrao/Store, macOS) e Claude CLI."""
    import sys

    python_exe = sys.executable
    if python_exe.lower().endswith("pythonw.exe"):
        python_exe = python_exe[:-len("pythonw.exe")] + "python.exe"
    src_dir = str(Path(__file__).resolve().parent.parent)
    server = {
        "command": python_exe,
        "args": ["-m", "antigravity_plugin.mcp_bridge"],
        "env": {"PYTHONPATH": src_dir},
    }
    if sys.platform == "darwin":
        primary = Path(os.path.expanduser("~/Library/Application Support/Claude/claude_desktop_config.json"))
    else:
        primary = Path(os.path.expandvars(r"%APPDATA%\Claude\claude_desktop_config.json"))

    targets: list[Path] = [primary]
    # Claude Desktop 3P (%LOCALAPPDATA%\Claude-3p\claude_desktop_config.json)
    localapp = Path(os.environ.get("LOCALAPPDATA") or "")
    claude_3p_cfg = localapp / "Claude-3p" / "claude_desktop_config.json"
    if claude_3p_cfg.parent.is_dir() and claude_3p_cfg not in targets:
        targets.append(claude_3p_cfg)
    # Pacote Windows Store (MSIX) do Claude Desktop, quando instalado
    pkg_dir = localapp / "Packages"
    if pkg_dir.is_dir():
        try:
            for d in pkg_dir.glob("*Claude*"):
                cand = d / "LocalCache" / "Roaming" / "Claude" / "claude_desktop_config.json"
                if cand.parent.is_dir() and cand not in targets:
                    targets.append(cand)
        except OSError:
            pass
    cli_cfg = Path(os.path.expanduser("~/.claude.json"))
    if cli_cfg.is_file() and cli_cfg not in targets:
        targets.append(cli_cfg)

    any_changed = False
    primary_backup = ""
    written_paths: list[str] = []
    for path in targets:
        existed = path.is_file()
        try:
            raw = path.read_text(encoding="utf-8-sig") if existed else ""
            data = json.loads(raw) if raw.strip() else {}
            if not isinstance(data, dict):
                continue
        except Exception:
            continue
        backup = _backup(path) if (existed and raw.strip()) else ""
        if path == primary:
            primary_backup = backup
        servers = data.setdefault("mcpServers", {})
        if not isinstance(servers, dict):
            servers = {}
            data["mcpServers"] = servers
        previous = servers.get("antigravity-canalqb")
        servers["antigravity-canalqb"] = server
        _write_json(path, data)
        written_paths.append(str(path))
        if previous != server:
            any_changed = True

    out = {"ok": True, "path": str(primary), "paths": written_paths, "backup": primary_backup, "changed": any_changed}
    if restart_app and out["changed"]:
        out["restart"] = _restart_desktop_app()
    return out


def sync_gateway_url() -> dict:
    """Atualiza rapidamente URL do gateway e autenticacao estatica no Claude CLI e Desktop 3P.

    Seguro para rodar na inicializacao do servidor (inclusive quando a porta local muda de 50998
    para outra porta livre), sem reiniciar o Claude Desktop nem disparar chamadas HTTP externas.
    """
    url = GATEWAY % proxy_manager.get_web_port()
    out: dict[str, Any] = {"ok": True, "gateway": url, "cli_updated": False, "desktop_updated": False}

    cli_path = detect_cli_settings()
    if cli_path:
        try:
            data = json.loads(cli_path.read_text(encoding="utf-8"))
            env = data.get("env") if isinstance(data.get("env"), dict) else None
            if env is not None:
                cur_base = str(env.get("ANTHROPIC_BASE_URL") or env.get("ANTHROPIC_API_BASE_URL") or "")
                if cur_base.startswith("http://127.0.0.1:") or cur_base.startswith("http://localhost:"):
                    changed = False
                    for key in ("ANTHROPIC_BASE_URL", "ANTHROPIC_API_BASE_URL", "CLAUDE_AGENT_API_BASE_URL"):
                        if env.get(key) != url:
                            env[key] = url
                            changed = True
                    if not env.get("ANTHROPIC_API_KEY"):
                        env["ANTHROPIC_API_KEY"] = PLACEHOLDER_KEY
                        changed = True
                    if changed:
                        _backup(cli_path)
                        _write_json(cli_path, data)
                        out["cli_updated"] = True
        except Exception:
            pass

    profile = detect_desktop_profile()
    if profile:
        cfg_path, _meta_path, cfg = profile
        try:
            cur_base = str(cfg.get("inferenceGatewayBaseUrl") or "")
            is_local = (
                cur_base.startswith("http://127.0.0.1:")
                or cur_base.startswith("http://localhost:")
                or str(cfg.get("inferenceProvider") or "") == "gateway"
            )
            if is_local:
                changed = False
                if cfg.get("inferenceGatewayBaseUrl") != url:
                    cfg["inferenceGatewayBaseUrl"] = url
                    changed = True
                if cfg.get("inferenceProvider") != "gateway":
                    cfg["inferenceProvider"] = "gateway"
                    changed = True
                if cfg.get("inferenceCredentialKind") != "static":
                    cfg["inferenceCredentialKind"] = "static"
                    changed = True
                if cfg.get("inferenceGatewayAuthScheme") != "x-api-key":
                    cfg["inferenceGatewayAuthScheme"] = "x-api-key"
                    changed = True
                if not cfg.get("inferenceGatewayApiKey"):
                    cfg["inferenceGatewayApiKey"] = PLACEHOLDER_KEY
                    changed = True
                if cfg.get("modelDiscoveryEnabled") is not False:
                    cfg["modelDiscoveryEnabled"] = False
                    changed = True
                if changed:
                    _backup(cfg_path)
                    _write_json(cfg_path, cfg)
                    out["desktop_updated"] = True
        except Exception:
            pass
    return out


def integrate(validate: bool = True, restart_app: bool = True, allow_unvalidated: bool = True) -> dict:
    """Aplica a integracao Claude CLI + Desktop; segura para reexecutar."""
    db.init_db()
    result: dict[str, Any] = {"ok": True, "gateway": GATEWAY % proxy_manager.get_web_port()}
    # Preserva uma selecao ja configurada e valida (idempotente)
    by_ext = {m.get("external_model_id"): m for m in providers.list_gateway_models()
              if m.get("external_model_id")}
    try:
        saved = json.loads(db.get_setting("anthropic_route_map", "{}") or "{}")
    except Exception:
        saved = {}
    if isinstance(saved, dict) and len(saved) >= 3 and all(v in by_ext for v in saved.values()):
        route_map = {k: v for k, v in saved.items() if v in by_ext}
        entries = []
        for name, ext in route_map.items():
            m = by_ext[ext]
            entries.append({"name": name, "labelOverride": "%s - %s" % (
                m.get("provider_name") or m.get("provider_id") or "Gateway",
                m.get("display_name") or ext)})
        entries.sort(key=lambda e: (e.get("labelOverride") or e["name"]).casefold())
        validated = True
        result["preserved_existing_map"] = True
    else:
        route_map, entries, validated = build_catalog(validate=validate)
        if validate and not validated and not allow_unvalidated:
            result.update({"ok": False, "skipped": True,
                           "reason": "gateway nao respondeu; configuracao existente preservada"})
            return result
    result["route_map_count"] = len(route_map)
    result["entries"] = [e["labelOverride"] for e in entries]
    result["validated"] = validated
    if route_map:
        db.set_setting("anthropic_route_map", json.dumps(route_map, ensure_ascii=False), "claude_integration")
        db.set_setting("anthropic_default_model", next(iter(route_map.values()), providers.DEFAULT_ANTHROPIC_MODEL),
                       "claude_integration")

    # Claude Code CLI
    cli_path = detect_cli_settings()
    if cli_path:
        try:
            data = json.loads(cli_path.read_text(encoding="utf-8"))
            changed = _backup(cli_path)
            env = data.setdefault("env", {})
            url = GATEWAY % proxy_manager.get_web_port()
            for key in ("ANTHROPIC_BASE_URL", "ANTHROPIC_API_BASE_URL", "CLAUDE_AGENT_API_BASE_URL"):
                env[key] = url
            env["ANTHROPIC_API_KEY"] = PLACEHOLDER_KEY
            env.setdefault("NO_PROXY", "127.0.0.1,localhost,::1")
            env.setdefault("no_proxy", "127.0.0.1,localhost,::1")
            helper = data.pop("apiKeyHelper", None)
            _write_json(cli_path, data)
            result["cli"] = {"ok": True, "path": str(cli_path), "backup": changed, "removed_api_key_helper": bool(helper)}
        except Exception as exc:
            result["cli"] = {"ok": False, "error": type(exc).__name__}
    else:
        result["cli"] = {"ok": True, "skipped": True}

    # Claude Desktop (apenas perfis 3P/gateway existentes)
    profile = detect_desktop_profile()
    if profile:
        cfg_path, meta_path, cfg = profile
        try:
            backup = _backup(cfg_path)
            cfg["inferenceGatewayBaseUrl"] = GATEWAY % proxy_manager.get_web_port()
            cfg["inferenceGatewayAuthScheme"] = "x-api-key"
            cfg["inferenceCredentialKind"] = "static"
            cfg["inferenceProvider"] = "gateway"
            cfg["inferenceGatewayApiKey"] = PLACEHOLDER_KEY
            if entries:
                cfg["inferenceModels"] = entries
            cfg["modelDiscoveryEnabled"] = False
            _write_json(cfg_path, cfg)
            meta_backup = ""
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                meta_backup = _backup(meta_path)
                for entry in meta.get("entries") or []:
                    if entry.get("id") == cfg_path.stem:
                        entry["name"] = "Antigravity CanalQb"
                _write_json(meta_path, meta)
            except Exception:
                pass
            result["desktop"] = {"ok": True, "path": str(cfg_path), "backup": backup, "meta_backup": meta_backup}
            if restart_app:
                result["desktop"]["restart"] = _restart_desktop_app()
        except Exception as exc:
            result["desktop"] = {"ok": False, "error": type(exc).__name__}
    else:
        result["desktop"] = {"ok": True, "skipped": True, "reason": "nenhum perfil 3P/gateway encontrado"}
    try:
        result["mcp"] = register_mcp(restart_app=restart_app and not result["desktop"].get("restart", {}).get("restarted"))
    except Exception as exc:
        result["mcp"] = {"ok": False, "error": type(exc).__name__}
    return result
