"""Atualizacao automatica a partir do GitHub (canalqb/antigravity_plugin, branch main)."""
from __future__ import annotations

import datetime
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

from . import paths

REPO = "canalqb/antigravity_plugin"
BRANCH = "main"
COMMIT_API = "https://api.github.com/repos/%s/commits/%s" % (REPO, BRANCH)
ZIP_URL = "https://github.com/%s/archive/refs/heads/%s.zip" % (REPO, BRANCH)
USER_AGENT = "Antigravity-plugin-canalqb-updater/%s" % paths.version()
COPY_DIRS = ("src", "tray", "assets", "install")
COPY_FILES = ("VERSION", "README.md", "LEIA-ME.txt", "CHANGELOG.md", "LICENSE")
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def _marker_path() -> Path:
    return paths.data_dir() / "update_state.json"


def _read_marker() -> dict:
    p = _marker_path()
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _write_marker(data: dict) -> None:
    p = _marker_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, p)
    except Exception:
        pass


def _progress(progress_file: str | None, percent: int, status: str) -> None:
    pct = max(0, min(100, int(percent)))
    if not progress_file:
        return
    try:
        p = Path(progress_file)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps({"percent": pct, "status": status}, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, p)
    except Exception:
        pass


def _http_get(url: str, timeout: float = 20.0, accept: str = "application/json"):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept})
    return urllib.request.urlopen(req, timeout=timeout)


REFS_URL = "https://github.com/%s.git/info/refs?service=git-upload-pack" % REPO


def remote_commit(timeout: float = 15.0) -> dict:
    """Obtem o commit atual da branch main via info/refs (sem rate limit de API) com fallback na API."""
    sha = ""
    try:
        req = urllib.request.Request(REFS_URL, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8", errors="ignore")
        import re as _re
        m = _re.search(r"([0-9a-f]{40})\s+refs/heads/%s\b" % BRANCH, raw)
        if m:
            sha = m.group(1)
    except Exception:
        sha = ""
    if sha:
        return {"sha": sha, "message": "Atualizacao disponivel no GitHub", "date": "", "url": ""}
    with _http_get(COMMIT_API, timeout=timeout) as r:
        data = json.loads(r.read().decode("utf-8", errors="replace"))
    commit = (data.get("commit") or {})
    return {
        "sha": str(data.get("sha") or ""),
        "message": str((commit.get("message") or "").splitlines()[0])[:160],
        "date": str(((commit.get("committer") or {}).get("date") or "")),
        "url": str(data.get("html_url") or ""),
    }


def check_update(timeout: float = 15.0) -> dict:
    local = _read_marker()
    current = str(local.get("commit") or "")
    try:
        remote = remote_commit(timeout=timeout)
    except Exception as exc:
        return {"ok": False, "update_available": False, "current": current,
                "error": "Falha ao consultar GitHub: %s" % type(exc).__name__}
    sha = remote.get("sha") or ""
    return {
        "ok": bool(sha),
        "current": current,
        "remote": sha,
        "update_available": bool(sha and sha != current),
        "message": remote.get("message") or "",
        "date": remote.get("date") or "",
    }


def mark_current() -> dict:
    try:
        remote = remote_commit()
    except Exception as exc:
        return {"ok": False, "error": "Falha ao consultar GitHub: %s" % type(exc).__name__}
    marker = _read_marker()
    marker.update({"commit": remote["sha"], "updated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
                   "version": paths.version()})
    _write_marker(marker)
    return {"ok": True, "commit": remote["sha"]}


def _safe_extract(zf: zipfile.ZipFile, dest: Path) -> None:
    root = dest.resolve()
    for info in zf.infolist():
        name = info.filename.replace("\\", "/")
        if name.startswith("/") or ".." in Path(name).parts:
            continue
        target = (root / name).resolve()
        if root not in target.parents and target != root:
            continue
        zf.extract(info, root)


def _copy_tree(src: Path, dst: Path) -> None:
    def _ignore(_dir, names):
        return [n for n in names if n in ("__pycache__", ".git", "node_modules") or n.endswith(".pyc")]
    shutil.copytree(src, dst, dirs_exist_ok=True, ignore=_ignore)


def _run_init(install_root: Path) -> int:
    try:
        env = dict(os.environ)
        env["PYTHONPATH"] = str(install_root / "src")
        env["ANTIGRAVITY_PLUGIN_DATA_DIR"] = str(paths.data_dir())
        cp = subprocess.run(
            [sys.executable, "-m", "antigravity_plugin", "init", "--json"],
            cwd=str(install_root), env=env, capture_output=True, text=True,
            timeout=120, encoding="utf-8", errors="replace",
            creationflags=CREATE_NO_WINDOW,
        )
        return int(cp.returncode)
    except Exception:
        return 1


def apply_update(progress_file: str | None = None, force: bool = False) -> dict:
    _progress(progress_file, 2, "Verificando atualizacoes no GitHub...")
    chk = check_update()
    if not chk.get("ok"):
        _progress(progress_file, 100, "Falha ao verificar atualizacao")
        return {"ok": False, "updated": False, "error": chk.get("error") or "falha ao consultar GitHub"}
    if not chk.get("update_available") and not force:
        _progress(progress_file, 100, "Tudo atualizado")
        return {"ok": True, "updated": False, "current": chk.get("current"), "remote": chk.get("remote"),
                "message": "Sistema ja esta na versao mais recente."}

    remote_sha = chk.get("remote") or ""
    install_root = Path(os.environ.get("ANTIGRAVITY_UPDATE_TARGET") or paths.app_root())
    if not (install_root / "src" / "antigravity_plugin" / "__main__.py").exists():
        _progress(progress_file, 100, "Pasta de instalacao nao encontrada")
        return {"ok": False, "updated": False, "error": "Pasta de instalacao invalida: %s" % install_root}

    tmp_root = Path(tempfile.mkdtemp(prefix="apc-update-"))
    zip_path = tmp_root / "main.zip"
    try:
        _progress(progress_file, 5, "Baixando atualizacao do GitHub...")
        with _http_get(ZIP_URL, timeout=120.0, accept="application/zip") as r, open(zip_path, "wb") as f:
            total = int(r.headers.get("Content-Length") or 0)
            done = 0
            while True:
                chunk = r.read(65536)
                if not chunk:
                    break
                f.write(chunk)
                done += len(chunk)
                if total > 0:
                    pct = 5 + int((done / total) * 45)
                else:
                    pct = min(50, 5 + done // 300000)
                _progress(progress_file, pct, "Baixando atualizacao do GitHub...")

        _progress(progress_file, 52, "Extraindo arquivos...")
        extract_dir = tmp_root / "extract"
        extract_dir.mkdir()
        with zipfile.ZipFile(zip_path) as zf:
            _safe_extract(zf, extract_dir)
        src_root = None
        for cand in extract_dir.iterdir():
            if (cand / "src" / "antigravity_plugin" / "__main__.py").exists():
                src_root = cand
                break
        if not src_root:
            raise RuntimeError("estrutura do repositorio nao reconhecida")
        if src_root.resolve() == install_root.resolve():
            raise RuntimeError("origem igual ao destino")

        _progress(progress_file, 65, "Aplicando arquivos atualizados...")
        for dname in COPY_DIRS:
            s = src_root / dname
            if s.is_dir():
                _copy_tree(s, install_root / dname)
        for fname in COPY_FILES:
            s = src_root / fname
            if s.is_file():
                shutil.copy2(s, install_root / fname)

        marker = {**_read_marker(), "commit": remote_sha, "updated_at":
                  datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")}
        _write_marker(marker)

        _progress(progress_file, 85, "Atualizando configuracao e modelos...")
        init_code = _run_init(install_root)

        _progress(progress_file, 100, "Atualizacao concluida")
        return {
            "ok": True, "updated": True, "commit": remote_sha,
            "previous": chk.get("current") or "", "message": chk.get("message") or "",
            "init_code": init_code,
        }
    except Exception as exc:
        _progress(progress_file, 100, "Falha na atualizacao: %s" % type(exc).__name__)
        return {"ok": False, "updated": False, "error": "%s: %s" % (type(exc).__name__, str(exc)[:200])}
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)
