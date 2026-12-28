"""Integracao com o Windows: iniciar com o Windows (HKCU Run) e atalhos."""
from __future__ import annotations

import os
import sys
from pathlib import Path

from . import db, paths

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "AntigravityPluginCanalqb"
UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\\" + paths.APP_ID


def _winreg():
    """Devolve o modulo winreg ou None fora do Windows."""
    try:
        import winreg
    except ImportError:
        return None
    return winreg


def _vbs_path() -> Path:
    for base in (paths.default_install_dir(), paths.app_root()):
        p = base / "tray" / "launch_tray.vbs"
        if p.exists():
            return p
    return paths.default_install_dir() / "tray" / "launch_tray.vbs"


def startup_command() -> str:
    vbs = _vbs_path()
    return 'wscript.exe "%s" --startup' % vbs


def is_startup_enabled() -> bool:
    winreg = _winreg()
    if winreg is None:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_READ) as key:
            try:
                winreg.QueryValueEx(key, VALUE_NAME)
                return True
            except FileNotFoundError:
                return False
    except OSError:
        return False


def set_startup(enabled: bool, origin: str = "ui") -> dict:
    winreg = _winreg()
    if winreg is None:
        return {"ok": False, "enabled": False, "message": "Iniciar com o Windows suportado apenas no Windows."}
    try:
        if enabled:
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                winreg.SetValueEx(key, VALUE_NAME, 0, winreg.REG_SZ, startup_command())
        else:
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                    winreg.DeleteValue(key, VALUE_NAME)
            except FileNotFoundError:
                pass
        db.set_setting("start_with_windows", "1" if enabled else "0", origin)
        return {"ok": True, "enabled": enabled, "command": startup_command() if enabled else ""}
    except OSError as exc:
        return {"ok": False, "enabled": is_startup_enabled(), "message": str(exc)}


def read_uninstall_info() -> dict:
    winreg = _winreg()
    if winreg is None:
        return {}
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY, 0, winreg.KEY_READ) as key:
            out = {}
            i = 0
            while True:
                try:
                    name, value, _ = winreg.EnumValue(key, i)
                    out[name] = value
                    i += 1
                except OSError:
                    break
            return out
    except OSError:
        return {}
