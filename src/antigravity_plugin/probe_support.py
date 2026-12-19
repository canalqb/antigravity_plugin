"""Sondagem de hardware/servicos locais e compatibilidade com NVIDIA NIM local."""
from __future__ import annotations

import os
import platform
import shutil
import subprocess
from typing import Any


def _ps(cmd: str, timeout: int = 12) -> str:
    if os.name != "nt":
        return ""
    try:
        cp = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd],
            capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace",
            creationflags=(0x08000000 if os.name == "nt" else 0),
        )
        return (cp.stdout or "").strip()
    except Exception:
        return ""


def probe_hardware() -> dict[str, Any]:
    info: dict[str, Any] = {
        "os": "%s %s" % (platform.system(), platform.release()),
        "arch": platform.machine(),
        "cpu": platform.processor() or "",
        "ram_gb": None,
        "gpus": [],
        "docker": bool(shutil.which("docker")),
        "wsl": False,
        "disk_free_gb": None,
        "nim_local_supported": False,
        "reasons": [],
    }
    if os.name == "nt":
        mem = _ps("(Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory")
        try:
            info["ram_gb"] = round(int(mem) / (1024 ** 3), 1)
        except (ValueError, TypeError):
            pass
        cpu_name = _ps("(Get-CimInstance Win32_Processor | Select-Object -First 1).Name")
        if cpu_name:
            info["cpu"] = cpu_name
        gpu_raw = _ps("Get-CimInstance Win32_VideoController | Select-Object -ExpandProperty Name")
        gpus = [g.strip() for g in gpu_raw.splitlines() if g.strip()]
        info["gpus"] = gpus
        nvidia_smi = shutil.which("nvidia-smi")
        info["nvidia_smi"] = bool(nvidia_smi)
        wsl = _ps("if (Get-Command wsl -ErrorAction SilentlyContinue) { (wsl -l -q 2>$null | Select-Object -First 1) }")
        info["wsl"] = bool(wsl.strip())
        has_nvidia_gpu = any("nvidia" in g.lower() or "geforce" in g.lower() or "rtx" in g.lower() or "quadro" in g.lower() for g in gpus) or bool(nvidia_smi)
        info["has_nvidia_gpu"] = has_nvidia_gpu
        try:
            usage = shutil.disk_usage(os.environ.get("SystemDrive", "C:") + "\\")
            info["disk_free_gb"] = round(usage.free / (1024 ** 3), 1)
        except OSError:
            pass
        reasons = []
        if not has_nvidia_gpu:
            reasons.append("Nenhuma GPU NVIDIA detectada neste computador.")
        if info["ram_gb"] is not None and info["ram_gb"] < 16:
            reasons.append("RAM abaixo do recomendado (16 GB).")
        if not info["docker"]:
            reasons.append("Docker Desktop nao instalado/detectado.")
        if not info["wsl"]:
            reasons.append("WSL2 nao detectado.")
        info["nim_local_supported"] = has_nvidia_gpu and bool(info["docker"]) and bool(info["wsl"]) and (info["ram_gb"] or 0) >= 16
        info["reasons"] = reasons if not info["nim_local_supported"] else []
        info["hint"] = (
            "Hardware compativel para NIM local (verificacao preliminar)."
            if info["nim_local_supported"]
            else "Use os modelos NVIDIA NIM hospedados via API; execucao local de NIM LLM exige GPU NVIDIA, Docker/WSL2 e RAM adequada."
        )
    else:
        info["reasons"] = ["Sondagem detalhada de NIM local disponivel apenas no Windows."]
        info["hint"] = "Use os modelos hospedados via API."
    return info
