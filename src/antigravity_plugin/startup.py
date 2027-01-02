"""Integracao de autoinicio: Windows (HKCU Run) e Linux (systemd --user)."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from . import db, paths

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "AntigravityPluginCanalqb"
UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\\" + paths.APP_ID
SYSTEMD_UNIT_NAME = "antigravity-plugin.service"


def _winreg():
    """Devolve o modulo winreg ou None fora do Windows."""
    try:
        import winreg
    except ImportError:
        return None
    return winreg


def _is_linux() -> bool:
    return sys.platform.startswith("linux")


def systemd_unit_path() -> Path:
    """Caminho do unit file systemd --user (~/.config/systemd/user/antigravity-plugin.service)."""
    xdg = (os.environ.get("XDG_CONFIG_HOME") or "").strip()
    base = Path(xdg) if xdg else (Path.home() / ".config")
    return base / "systemd" / "user" / SYSTEMD_UNIT_NAME


def _render_systemd_unit(port: int = 50998) -> str:
    py = sys.executable or "python3"
    src_dir = paths.app_root() / "src"
    data_dir = paths.data_dir()
    return (
        "[Unit]\n"
        "Description=%s (gateway local)\n"
        "After=network-online.target\n"
        "\n"
        "[Service]\n"
        "Type=simple\n"
        "Environment=\"ANTIGRAVITY_PLUGIN_DATA_DIR=%s\"\n"
        "Environment=\"PYTHONPATH=%s\"\n"
        "ExecStart=%s -m antigravity_plugin serve --port %d\n"
        "Restart=on-failure\n"
        "RestartSec=5\n"
        "\n"
        "[Install]\n"
        "WantedBy=default.target\n"
    ) % (paths.PRODUCT_NAME, data_dir, src_dir, py, int(port))


def _try_systemctl(*args: str) -> str:
    exe = shutil.which("systemctl")
    if not exe:
        return "systemctl indisponivel (unit gravado para uso futuro)"
    try:
        res = subprocess.run(
            [exe, "--user", *args],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if res.returncode == 0:
            return "ok"
        err = (res.stderr or res.stdout or "").strip().splitlines()
        return err[0][:180] if err else ("codigo %d" % res.returncode)
    except Exception as exc:
        return type(exc).__name__


def _vbs_path() -> Path:
    for base in (paths.default_install_dir(), paths.app_root()):
        p = base / "tray" / "launch_tray.vbs"
        if p.exists():
            return p
    return paths.default_install_dir() / "tray" / "launch_tray.vbs"


def startup_command() -> str:
    if _is_linux():
        return "%s -m antigravity_plugin serve" % (sys.executable or "python3")
    vbs = _vbs_path()
    return 'wscript.exe "%s" --startup' % vbs


def is_startup_enabled() -> bool:
    if _is_linux():
        try:
            return systemd_unit_path().is_file()
        except OSError:
            return False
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


def _set_linux_startup(enabled: bool, origin: str = "ui") -> dict:
    unit = systemd_unit_path()
    try:
        web_port = int(db.get_setting("web_port", "50998") or "50998")
    except (TypeError, ValueError):
        web_port = 50998
    try:
        if enabled:
            unit.parent.mkdir(parents=True, exist_ok=True)
            unit.write_text(_render_systemd_unit(web_port), encoding="utf-8", newline="\n")
            _try_systemctl("daemon-reload")
            note = _try_systemctl("enable", "--now", SYSTEMD_UNIT_NAME)
        else:
            note = _try_systemctl("disable", "--now", SYSTEMD_UNIT_NAME)
            if unit.exists():
                unit.unlink()
            _try_systemctl("daemon-reload")
        db.set_setting("start_with_windows", "1" if enabled else "0", origin)
        return {
            "ok": True,
            "enabled": enabled,
            "platform": "linux-systemd",
            "service_file": str(unit),
            "command": startup_command() if enabled else "",
            "systemctl_note": note,
        }
    except OSError as exc:
        return {"ok": False, "enabled": is_startup_enabled(), "message": str(exc)}


def set_startup(enabled: bool, origin: str = "ui") -> dict:
    if _is_linux():
        return _set_linux_startup(enabled, origin)
    winreg = _winreg()
    if winreg is None:
        return {"ok": False, "enabled": False, "message": "Autoinicio suportado no Windows (HKCU Run) e Linux (systemd --user)."}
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
