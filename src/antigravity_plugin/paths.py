"""Caminhos, identidade e versao do Antigravity plugin canalqb."""
from __future__ import annotations

import os
from pathlib import Path

PRODUCT_NAME = "Antigravity plugin canalqb"
APP_ID = "antigravity-plugin-canalqb"
PUBLISHER = "CanalQb"
DOMAIN = "https://canalqb.com.br"


def app_root() -> Path:
    """Raiz do projeto/instalacao (pasta que contem VERSION e src/)."""
    return Path(__file__).resolve().parents[2]


def version() -> str:
    """Le a versao da fonte unica (arquivo VERSION)."""
    candidatos = [app_root() / "VERSION"]
    local = os.environ.get("LOCALAPPDATA")
    if local:
        candidatos.append(Path(local) / "Programs" / APP_ID / "VERSION")
    for vf in candidatos:
        try:
            if vf.exists():
                txt = vf.read_text(encoding="utf-8", errors="replace").strip()
                if txt:
                    return txt
        except OSError:
            pass
    return "0.0.0"


def _local_appdata() -> Path:
    """Base de dados do usuario: LOCALAPPDATA no Windows; XDG_DATA_HOME (~/.local/share) fora dele."""
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local"))
    xdg = (os.environ.get("XDG_DATA_HOME") or "").strip()
    if xdg:
        return Path(xdg)
    return Path.home() / ".local" / "share"


def default_install_dir() -> Path:
    if os.name == "nt":
        return _local_appdata() / "Programs" / APP_ID
    return _local_appdata() / APP_ID


def data_dir() -> Path:
    """Pasta de dados do usuario: %LOCALAPPDATA%\\antigravity-plugin-canalqb."""
    env = os.environ.get("ANTIGRAVITY_PLUGIN_DATA_DIR")
    base = Path(env) if env else _local_appdata() / APP_ID
    base.mkdir(parents=True, exist_ok=True)
    return base


def logs_dir() -> Path:
    d = data_dir() / "logs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def db_path() -> Path:
    return data_dir() / "plugin.db"


def backup_dir() -> Path:
    d = data_dir() / "backup"
    d.mkdir(parents=True, exist_ok=True)
    return d


def tray_icon_path() -> Path:
    for base in (default_install_dir(), app_root()):
        p = base / "assets" / "tray.ico"
        if p.exists():
            return p
    return app_root() / "assets" / "tray.ico"


def default_addon_dir() -> Path:
    """Procura o complemento antigravity-add-model em locais usuais."""
    local = os.environ.get("LOCALAPPDATA")
    candidatos = []
    env = os.environ.get("ANTIGRAVITY_ADDON_PATH")
    if env:
        candidatos.append(Path(env))
    if local:
        candidatos.append(Path(local) / "Programs" / APP_ID / "addon")
    candidatos.append(Path.home() / "antigravity-add-model")
    for c in candidatos:
        if (c / "scripts" / "desktop-service.mjs").exists():
            return c
    return candidatos[-1] if candidatos else Path.home() / "antigravity-add-model"


def default_addon_data_dir() -> Path:
    return Path.home() / ".gemini" / "antigravity"


def python_exe() -> str:
    """Executavel Python usado (pythonw quando disponivel, para segundo plano)."""
    import sys

    return sys.executable


def startup_dir() -> Path:
    appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
