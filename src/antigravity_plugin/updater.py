"""Atualizacao automatica a partir do GitHub (canalqb/antigravity_plugin, branch main).

Contrato (docs/superpowers/specs/2026-12-27-systray-auto-update-design.md, Abordagem 1):
copia em segundo plano, travas de execucao/copia, manifesto de arquivos instalados e
marcador persistente com pending_restart. O reinicio fica a cargo do usuario.
"""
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
IGNORED_DIRS = ("__pycache__", ".git", "node_modules")
IGNORED_SUFFIXES = (".pyc", ".pyo")
COPY_LOCK_WAIT_SECONDS = 10.0
COPY_RETRY_DELAYS = (0.15, 0.3, 0.6)
LOCK_STALE_SECONDS = 30 * 60


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def _marker_path() -> Path:
    return paths.data_dir() / "update_state.json"


def _manifest_path() -> Path:
    return paths.data_dir() / "update_manifest.json"


def _run_lock_path() -> Path:
    return paths.data_dir() / "update_run.lock"


def _copy_lock_path() -> Path:
    return paths.data_dir() / "update_copy.lock"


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


def _read_manifest() -> list[str]:
    try:
        d = json.loads(_manifest_path().read_text(encoding="utf-8"))
        files = d.get("files") if isinstance(d, dict) else None
        return [str(x) for x in files] if isinstance(files, list) else []
    except Exception:
        return []


def _write_manifest(files: list[str]) -> None:
    p = _manifest_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({"files": sorted(set(files)), "updated_at": _now_iso()},
                                  ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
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


# ---------------------------------------------------------------------------
# Travas entre processos (PID + timestamp com recuperacao de trava obsoleta)
# ---------------------------------------------------------------------------
def _pid_alive(pid: int) -> bool:
    if not pid or pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes

            handle = ctypes.windll.kernel32.OpenProcess(0x00100000, False, int(pid))  # SYNCHRONIZE
            if handle:
                ctypes.windll.kernel32.CloseHandle(handle)
                return True
            return False
        except Exception:
            return False
    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _lock_info(path: Path) -> dict:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _lock_is_active(path: Path) -> bool:
    """True se o arquivo de trava existe e o processo dono ainda esta vivo (e nao expirou)."""
    if not path.exists():
        return False
    info = _lock_info(path)
    pid = int(info.get("pid") or 0)
    ts = float(info.get("ts") or 0)
    if pid and _pid_alive(pid):
        if ts and (time.time() - ts) > LOCK_STALE_SECONDS:
            return False
        return True
    return False


def _acquire_lock(path: Path) -> bool:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(2):
        try:
            fd = os.open(str(p), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                os.write(fd, json.dumps({"pid": os.getpid(), "ts": time.time()}).encode("utf-8"))
            finally:
                os.close(fd)
            return True
        except FileExistsError:
            if _lock_is_active(p):
                return False
            # trava obsoleta (processo morto ou expirada): remove e tenta de novo
            try:
                p.unlink()
            except OSError:
                return False
        except OSError:
            return False
    return False


def _release_lock(path: Path) -> None:
    p = Path(path)
    try:
        info = _lock_info(p)
        if int(info.get("pid") or 0) in (0, os.getpid()):
            p.unlink()
    except OSError:
        pass


def _wait_lock_released(path: Path, timeout: float) -> bool:
    deadline = time.time() + max(0.0, float(timeout))
    while True:
        if not _lock_is_active(path):
            return True
        if time.time() >= deadline:
            return False
        time.sleep(0.1)


def copy_lock_active() -> bool:
    """True enquanto a fase de copia de uma atualizacao em segundo plano esta em andamento."""
    return _lock_is_active(_copy_lock_path())


def wait_copy_lock(timeout: float = 15.0) -> bool:
    """Aguarda a trava de copia ser liberada (usado pelo ensure_server antes de subir o servidor)."""
    return _wait_lock_released(_copy_lock_path(), timeout)


# ---------------------------------------------------------------------------
# Estado publico do marcador
# ---------------------------------------------------------------------------
def state() -> dict:
    m = _read_marker()
    return {
        "ok": True,
        "commit": str(m.get("commit") or ""),
        "previous_commit": str(m.get("previous_commit") or ""),
        "version": str(m.get("version") or ""),
        "updated_at": str(m.get("updated_at") or ""),
        "pending_restart": bool(m.get("pending_restart")),
        "notified_commit": str(m.get("notified_commit") or ""),
        "last_check_at": str(m.get("last_check_at") or ""),
        "last_error": str(m.get("last_error") or ""),
        "busy": _lock_is_active(_run_lock_path()) or _lock_is_active(_copy_lock_path()),
    }


def clear_pending_restart() -> dict:
    marker = _read_marker()
    if marker.get("pending_restart"):
        marker["pending_restart"] = False
        _write_marker(marker)
    return {"ok": True, "pending_restart": False, "commit": str(marker.get("commit") or "")}


def mark_notified(commit: str) -> dict:
    commit = (commit or "").strip()
    marker = _read_marker()
    if commit:
        marker["notified_commit"] = commit
        _write_marker(marker)
    return {"ok": True, "notified_commit": str(marker.get("notified_commit") or "")}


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
        try:
            local["last_check_at"] = _now_iso()
            local["last_error"] = "Falha ao consultar GitHub: %s" % type(exc).__name__
            _write_marker(local)
        except Exception:
            pass
        return {"ok": False, "update_available": False, "current": current,
                "error": "Falha ao consultar GitHub: %s" % type(exc).__name__}
    sha = remote.get("sha") or ""
    try:
        local["last_check_at"] = _now_iso()
        local["last_error"] = ""
        _write_marker(local)
    except Exception:
        pass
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
    marker.update({"commit": remote["sha"], "updated_at": _now_iso(),
                   "version": paths.version(), "pending_restart": False})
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


def _is_ignored(name: str, is_dir: bool) -> bool:
    if is_dir:
        return name in IGNORED_DIRS
    return name.endswith(IGNORED_SUFFIXES) or name in IGNORED_DIRS


def _copy_file_with_retry(src: Path, dst: Path) -> None:
    last_exc: Exception | None = None
    for delay in (0.0,) + tuple(COPY_RETRY_DELAYS):
        if delay:
            time.sleep(delay)
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            return
        except OSError as exc:
            last_exc = exc
    raise OSError("arquivo bloqueado: %s (%s)" % (dst, type(last_exc).__name__))


def _copy_managed(src_root: Path, install_root: Path) -> list[str]:
    """Copia arquivo por arquivo as pastas/arquivos gerenciados; devolve a lista relativa instalada."""
    installed: list[str] = []
    for dname in COPY_DIRS:
        s_dir = src_root / dname
        if not s_dir.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(s_dir):
            dirnames[:] = [d for d in dirnames if not _is_ignored(d, True)]
            for fname in filenames:
                if _is_ignored(fname, False):
                    continue
                full = Path(dirpath) / fname
                rel = full.relative_to(src_root).as_posix()
                _copy_file_with_retry(full, install_root / rel)
                installed.append(rel)
    for fname in COPY_FILES:
        s_file = src_root / fname
        if s_file.is_file():
            _copy_file_with_retry(s_file, install_root / fname)
            installed.append(fname)
    return installed


def _remove_obsolete(install_root: Path, old_files: list[str], new_files: set[str]) -> list[str]:
    """Remove apenas caminhos do manifesto anterior que nao existem mais na versao nova."""
    warnings: list[str] = []
    root = install_root.resolve()
    managed_roots = set(COPY_DIRS) | set(COPY_FILES)
    for rel in old_files:
        rel = str(rel).replace("\\", "/")
        if rel in new_files:
            continue
        top = rel.split("/", 1)[0]
        if top not in managed_roots:
            continue
        target = (root / rel).resolve()
        if root not in target.parents:
            continue
        if not target.exists() or target.is_dir():
            continue
        try:
            target.unlink()
        except OSError as exc:
            warnings.append("nao foi possivel remover %s (%s)" % (rel, type(exc).__name__))
    return warnings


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


def _installed_version(install_root: Path) -> str:
    try:
        txt = (install_root / "VERSION").read_text(encoding="utf-8", errors="replace").strip()
        return txt or paths.version()
    except OSError:
        return paths.version()


def apply_update(progress_file: str | None = None, force: bool = False) -> dict:
    """Verifica, baixa e aplica a atualizacao em segundo plano (sem reiniciar nada).

    Devolve {"ok": True, "updated": True, "commit": ..., "pending_restart": True, ...} apos copiar
    tudo; o marcador so avanca depois da copia bem-sucedida. Se outra execucao estiver em andamento,
    devolve {"ok": False, "updated": False, "busy": True} sem mensagem de erro para a bandeja.
    """
    run_lock = _run_lock_path()
    if not _acquire_lock(run_lock):
        _progress(progress_file, 100, "Atualizacao ja em andamento")
        return {"ok": False, "updated": False, "busy": True}
    try:
        return _apply_update_locked(progress_file, force)
    finally:
        _release_lock(run_lock)


def _apply_update_locked(progress_file: str | None, force: bool) -> dict:
    _progress(progress_file, 2, "Verificando atualizacoes no GitHub...")
    chk = check_update()
    if not chk.get("ok"):
        _progress(progress_file, 100, "Falha ao verificar atualizacao")
        return {"ok": False, "updated": False, "error": chk.get("error") or "falha ao consultar GitHub"}
    if not chk.get("update_available") and not force:
        _progress(progress_file, 100, "Tudo atualizado")
        return {"ok": True, "updated": False, "current": chk.get("current"), "remote": chk.get("remote"),
                "pending_restart": bool(_read_marker().get("pending_restart")),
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

        copy_lock = _copy_lock_path()
        if not _acquire_lock(copy_lock):
            if not _wait_lock_released(copy_lock, COPY_LOCK_WAIT_SECONDS):
                _progress(progress_file, 100, "Atualizacao ja em andamento")
                return {"ok": False, "updated": False, "busy": True}
            if not _acquire_lock(copy_lock):
                return {"ok": False, "updated": False, "busy": True}
        try:
            _progress(progress_file, 65, "Aplicando arquivos atualizados...")
            old_files = _read_manifest()
            installed = _copy_managed(src_root, install_root)
            _progress(progress_file, 78, "Removendo arquivos obsoletos...")
            warnings = _remove_obsolete(install_root, old_files, set(installed))
            _write_manifest(installed)
        finally:
            _release_lock(copy_lock)

        _progress(progress_file, 85, "Atualizando configuracao e modelos...")
        init_code = _run_init(install_root)
        if init_code != 0:
            warnings.append("init retornou codigo %s" % init_code)

        marker = _read_marker()
        marker.update({
            "commit": remote_sha,
            "previous_commit": chk.get("current") or marker.get("previous_commit") or "",
            "version": _installed_version(install_root),
            "updated_at": _now_iso(),
            "pending_restart": True,
            "last_error": "",
        })
        _write_marker(marker)

        _progress(progress_file, 100, "Atualizacao concluida")
        return {
            "ok": True, "updated": True, "commit": remote_sha,
            "previous": chk.get("current") or "", "message": chk.get("message") or "",
            "pending_restart": True, "init_code": init_code, "warnings": warnings,
        }
    except Exception as exc:
        _progress(progress_file, 100, "Falha na atualizacao: %s" % type(exc).__name__)
        try:
            marker = _read_marker()
            marker["last_error"] = "%s: %s" % (type(exc).__name__, str(exc)[:200])
            _write_marker(marker)
        except Exception:
            pass
        return {"ok": False, "updated": False, "error": "%s: %s" % (type(exc).__name__, str(exc)[:200])}
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)
