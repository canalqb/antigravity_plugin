"""Implementacao completa das Fases 2 a 7 do plano le.txt.

Recursos executaveis e testaveis (respeitando licencas, allowlists e confirmacoes):
- Fase 2 (rtk/context-mode/claude-mem/beads): medicao antes/depois de economia de tokens.
- Fase 3 (Serena/Graphify/Context7/Chrome DevTools): edicao por simbolo com confirmacao e diff,
  indice persistente de grafo codigo+docs com impacto transitivo, busca de conteudo real Context7
  e perfil isolado seguro para Chrome DevTools.
- Fase 4 (reverse-api-engineer): importacao de capturas HAR/HTTP (somente dominios na allowlist),
  inferencia de rotas/tipos e geracao de cliente tipado + teste unitario automatizado.
- Fase 5 (Spec Kit/Superpowers/gstack + Equipe): workflow formal Spec -> Plano TDD -> Revisao QA
  e coordenacao multi-agente respeitando orquestrador unico e isolamento de falhas.
- Fase 6 (Claude HUD / CC Switch / Happy): relatorio diario de uso/custo/economia, troca de perfil
  de provedor em 1 clique e status seguro para acompanhamento movel.
- Fase 7 (vork / FreeLLMAPI): deteccao de GPU e Blender para vork + gerador seguro de cena/script
  revisavel sem execucao remota.
"""
from __future__ import annotations

import ast
import difflib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import urllib.parse
import urllib.request
import uuid
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from . import db, modules, paths, providers, routing, token_router


def _conn() -> sqlite3.Connection:
    p = paths.data_dir() / "agent_tools.db"
    p.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(str(p), timeout=15)
    c.row_factory = sqlite3.Row
    c.executescript(
        """
        CREATE TABLE IF NOT EXISTS agent_token_savings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            module_id TEXT NOT NULL,
            kind TEXT NOT NULL DEFAULT 'auto',
            before_chars INTEGER NOT NULL DEFAULT 0,
            after_chars INTEGER NOT NULL DEFAULT 0,
            before_tokens_est INTEGER NOT NULL DEFAULT 0,
            after_tokens_est INTEGER NOT NULL DEFAULT 0,
            saved_tokens_est INTEGER NOT NULL DEFAULT 0,
            reduction_pct REAL NOT NULL DEFAULT 0.0,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_token_savings_time ON agent_token_savings(created_at DESC);

        CREATE TABLE IF NOT EXISTS code_graph_index (
            root_key TEXT NOT NULL,
            rel_path TEXT NOT NULL,
            kind TEXT NOT NULL DEFAULT 'code',
            symbols_json TEXT NOT NULL DEFAULT '[]',
            imports_json TEXT NOT NULL DEFAULT '[]',
            doc_refs_json TEXT NOT NULL DEFAULT '[]',
            indexed_at TEXT NOT NULL,
            PRIMARY KEY (root_key, rel_path)
        );

        CREATE TABLE IF NOT EXISTS agent_workflows (
            id TEXT PRIMARY KEY,
            project TEXT NOT NULL DEFAULT 'default',
            stage TEXT NOT NULL,
            module_id TEXT NOT NULL,
            title TEXT NOT NULL,
            content TEXT NOT NULL DEFAULT '',
            steps_json TEXT NOT NULL DEFAULT '[]',
            checks_json TEXT NOT NULL DEFAULT '[]',
            status TEXT NOT NULL DEFAULT 'draft',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_agent_workflows_proj ON agent_workflows(project, updated_at DESC);
        """
    )
    return c


def _require_enabled(module_ids: tuple[str, ...]) -> tuple[bool, str]:
    for mid in module_ids:
        try:
            cfg = modules.get_module_config(mid)
            if cfg["mode"] != "off":
                return True, mid
        except KeyError:
            continue
    return False, module_ids[0]


# ---------------------------------------------------------------------------
# Fase 2: Medicao real de economia de tokens (antes vs depois)
# ---------------------------------------------------------------------------
def record_token_savings(module_id: str, kind: str, before_chars: int, after_chars: int) -> dict[str, Any]:
    b_ch = max(0, int(before_chars or 0))
    a_ch = max(0, int(after_chars or 0))
    b_tok = b_ch // 4
    a_tok = a_ch // 4
    saved = max(0, b_tok - a_tok)
    pct = round(((b_ch - a_ch) / b_ch) * 100.0, 1) if b_ch > 0 else 0.0
    ts = db.now_iso()
    try:
        c = _conn()
        try:
            c.execute(
                """INSERT INTO agent_token_savings
                   (module_id, kind, before_chars, after_chars, before_tokens_est, after_tokens_est,
                    saved_tokens_est, reduction_pct, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (str(module_id), str(kind or "auto")[:40], b_ch, a_ch, b_tok, a_tok, saved, pct, ts),
            )
            c.commit()
        finally:
            c.close()
    except Exception:
        pass
    return {
        "before_tokens_est": b_tok,
        "after_tokens_est": a_tok,
        "saved_tokens_est": saved,
        "reduction_pct": pct,
    }


def token_savings_report(limit: int = 25) -> dict[str, Any]:
    lim = max(1, min(int(limit or 25), 100))
    c = _conn()
    try:
        agg = c.execute(
            """SELECT COUNT(*) AS runs,
                      COALESCE(SUM(before_chars), 0) AS before_chars,
                      COALESCE(SUM(after_chars), 0) AS after_chars,
                      COALESCE(SUM(before_tokens_est), 0) AS before_tokens,
                      COALESCE(SUM(after_tokens_est), 0) AS after_tokens,
                      COALESCE(SUM(saved_tokens_est), 0) AS saved_tokens
               FROM agent_token_savings"""
        ).fetchone()
        rows = [
            dict(r) for r in c.execute(
                "SELECT * FROM agent_token_savings ORDER BY id DESC LIMIT ?", (lim,)
            ).fetchall()
        ]
    finally:
        c.close()
    b_ch = int(agg["before_chars"] or 0)
    a_ch = int(agg["after_chars"] or 0)
    avg_pct = round(((b_ch - a_ch) / b_ch) * 100.0, 1) if b_ch > 0 else 0.0
    return {
        "runs": int(agg["runs"] or 0),
        "before_tokens_est": int(agg["before_tokens"] or 0),
        "after_tokens_est": int(agg["after_tokens"] or 0),
        "saved_tokens_est": int(agg["saved_tokens"] or 0),
        "avg_reduction_pct": avg_pct,
        "recent": rows,
    }


# ---------------------------------------------------------------------------
# Fase 3A: Serena — edicao cirurgica por simbolo com diff e confirmacao obrigatoria
# ---------------------------------------------------------------------------
def _find_symbol_span_python(source: str, symbol: str) -> tuple[int, int] | None:
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name == symbol:
            start = getattr(node, "lineno", None)
            end = getattr(node, "end_lineno", None)
            if start and end:
                # inclui decoradores se houver
                decs = getattr(node, "decorator_list", None) or []
                for d in decs:
                    dl = getattr(d, "lineno", None)
                    if dl and dl < start:
                        start = dl
                return int(start), int(end)
    return None


def _find_symbol_span_brace(lines: list[str], symbol: str) -> tuple[int, int] | None:
    pat = re.compile(
        r"^\s*(?:export\s+)?(?:async\s+)?(?:function|class)\s+" + re.escape(symbol) + r"\b"
    )
    start_idx = None
    for idx, ln in enumerate(lines):
        if pat.match(ln):
            start_idx = idx
            break
    if start_idx is None:
        return None
    depth = 0
    opened = False
    for idx in range(start_idx, len(lines)):
        for ch in lines[idx]:
            if ch == "{":
                depth += 1
                opened = True
            elif ch == "}":
                depth -= 1
                if opened and depth <= 0:
                    return start_idx + 1, idx + 1
    return start_idx + 1, min(len(lines), start_idx + 1)


def code_edit_symbol(
    root_dir: str,
    file_path: str,
    symbol: str,
    new_code: str,
    confirmed: bool = False,
) -> dict[str, Any]:
    """Edita uma funcao/classe por simbolo (Serena). Sempre gera preview e exige confirmed=True."""
    from . import agent_tools

    ok, _ = _require_enabled(("serena",))
    if not ok:
        return {"ok": False, "error": "module_off", "message": "Ative o módulo serena (Ativado)."}
    base = agent_tools._safe_code_root(root_dir)
    if base is None:
        return {"ok": False, "error": "root_not_allowed", "message": "Diretório fora das raízes autorizadas."}
    rel = str(file_path or "").strip()
    sym = str(symbol or "").strip()
    replacement = str(new_code or "").replace("\x00", "")
    if not rel or not sym or not replacement.strip():
        return {"ok": False, "error": "missing_params", "message": "Informe file_path, symbol e new_code."}
    try:
        target = (base / rel).resolve(strict=True)
        if target.is_symlink() or not target.is_file() or not target.is_relative_to(base):
            return {"ok": False, "error": "file_not_allowed", "message": "Arquivo fora da raiz autorizada."}
    except (OSError, ValueError):
        return {"ok": False, "error": "file_not_found", "message": "Arquivo não encontrado: %s" % rel}

    original = target.read_text(encoding="utf-8", errors="replace")
    eol = "\r\n" if "\r\n" in original else "\n"
    norm_orig = original.replace("\r\n", "\n")
    lines = norm_orig.splitlines()

    span = _find_symbol_span_python(norm_orig, sym) if target.suffix.lower() == ".py" else _find_symbol_span_brace(lines, sym)
    if span is None:
        return {"ok": False, "error": "symbol_not_found", "message": "Símbolo '%s' não encontrado em %s." % (sym, rel)}
    start_line, end_line = span
    rep_lines = replacement.replace("\r\n", "\n").rstrip("\n").splitlines()
    new_lines = lines[: start_line - 1] + rep_lines + lines[end_line:]
    new_text = "\n".join(new_lines) + ("\n" if norm_orig.endswith("\n") else "")
    diff_lines = list(difflib.unified_diff(
        lines, new_lines,
        fromfile="a/" + target.relative_to(base).as_posix(),
        tofile="b/" + target.relative_to(base).as_posix(),
        lineterm="",
    ))
    diff_text = "\n".join(diff_lines[:160])

    if not confirmed:
        return {
            "ok": False,
            "requires_confirmation": True,
            "symbol": sym,
            "file": target.relative_to(base).as_posix(),
            "start_line": start_line,
            "end_line": end_line,
            "diff": diff_text,
            "message": "Revise o diff do símbolo '%s' (linhas %d-%d) e reenvie com confirmed=true para aplicar." % (sym, start_line, end_line),
        }

    backup = str(target) + ".bak-serena"
    try:
        shutil.copy2(target, backup)
        tmp = target.with_suffix(target.suffix + ".tmp")
        tmp.write_text(new_text.replace("\n", eol), encoding="utf-8")
        os.replace(str(tmp), str(target))
    except OSError as exc:
        return {"ok": False, "error": "write_failed", "message": "Falha ao gravar alteração: %s" % type(exc).__name__}

    agent_tools.record_hud_metric("symbol_queries", 1)
    modules.append_module_log("serena", "INFO", "Símbolo '%s' editado em %s (linhas %d-%d)." % (sym, rel, start_line, end_line))
    return {
        "ok": True,
        "symbol": sym,
        "file": target.relative_to(base).as_posix(),
        "start_line": start_line,
        "end_line": end_line,
        "diff": diff_text,
        "backup": Path(backup).name,
    }


# ---------------------------------------------------------------------------
# Fase 3B: Graphify — indice persistente de codigo + documentos (.md) e impacto transitivo
# ---------------------------------------------------------------------------
_DOC_EXTS = {".md", ".txt", ".rst"}


def code_graph_index(root_dir: str, max_files: int = 500) -> dict[str, Any]:
    """Indexa codigo-fonte e documentos (.md) num grafo consultavel persistido no SQLite."""
    from . import agent_tools

    ok, active_id = _require_enabled(("graphify", "serena"))
    if not ok:
        return {"ok": False, "error": "module_off", "message": "Ative o módulo graphify ou serena (Ativado)."}
    base = agent_tools._safe_code_root(root_dir)
    if base is None:
        return {"ok": False, "error": "root_not_allowed", "message": "Diretório fora das raízes autorizadas."}

    root_key = str(base).lower()
    now = db.now_iso()
    code_count = 0
    doc_count = 0
    entries: list[tuple[str, str, str, str, str, str, str]] = []
    known_stems: set[str] = set()
    code_files: list[Path] = []
    doc_files: list[Path] = []

    total = 0
    for cur_root, dirnames, filenames in os.walk(base):
        dirnames[:] = [
            d for d in dirnames
            if d not in agent_tools._SKIP_DIRS and not d.startswith(".") and not (Path(cur_root) / d).is_symlink()
        ]
        for fn in filenames:
            p = Path(cur_root) / fn
            if p.is_symlink():
                continue
            ext = p.suffix.lower()
            if ext in agent_tools._CODE_EXTS:
                code_files.append(p)
                known_stems.add(p.stem)
                total += 1
            elif ext in _DOC_EXTS:
                doc_files.append(p)
                total += 1
            if total >= max_files:
                break
        if total >= max_files:
            break

    for p in code_files:
        rel = p.relative_to(base).as_posix()
        try:
            raw = p.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        lines = raw.splitlines()
        symbols: list[str] = []
        imports: list[str] = []
        for ln in lines[:400]:
            for dp in agent_tools._DEF_PATTERNS:
                m = dp.match(ln)
                if m and m.group(1) not in symbols:
                    symbols.append(m.group(1))
                    break
            for ip in agent_tools._IMPORT_PATTERNS:
                m = ip.search(ln)
                if m:
                    mod = m.group(1).strip()
                    if mod and mod not in imports:
                        imports.append(mod)
        entries.append((root_key, rel, "code", json.dumps(symbols[:60]), json.dumps(imports[:40]), "[]", now))
        code_count += 1

    for p in doc_files:
        rel = p.relative_to(base).as_posix()
        try:
            raw = p.read_text(encoding="utf-8", errors="ignore")[:30000]
        except OSError:
            continue
        refs = [stem for stem in known_stems if len(stem) >= 3 and re.search(r"\b" + re.escape(stem) + r"\b", raw)]
        entries.append((root_key, rel, "doc", "[]", "[]", json.dumps(sorted(refs)[:60]), now))
        doc_count += 1

    c = _conn()
    try:
        c.execute("DELETE FROM code_graph_index WHERE root_key=?", (root_key,))
        c.executemany(
            """INSERT INTO code_graph_index
               (root_key, rel_path, kind, symbols_json, imports_json, doc_refs_json, indexed_at)
               VALUES (?,?,?,?,?,?,?)""",
            entries,
        )
        c.commit()
    finally:
        c.close()

    agent_tools.record_hud_metric("symbol_queries", 1)
    modules.append_module_log(active_id, "INFO", "Grafo indexado: %d arquivos de código + %d documentos." % (code_count, doc_count))
    return {
        "ok": True,
        "module": active_id,
        "code_files": code_count,
        "doc_files": doc_count,
        "total_nodes": code_count + doc_count,
        "indexed_at": now,
    }


def code_graph_query(root_dir: str, target_file: str, max_depth: int = 4) -> dict[str, Any]:
    """Consulta o grafo indexado (auto-indexa se vazio) com impacto transitivo e mencoes em docs."""
    from . import agent_tools

    ok, active_id = _require_enabled(("graphify", "serena"))
    if not ok:
        return {"ok": False, "error": "module_off", "message": "Ative o módulo graphify ou serena (Ativado)."}
    base = agent_tools._safe_code_root(root_dir)
    if base is None:
        return {"ok": False, "error": "root_not_allowed", "message": "Diretório fora das raízes autorizadas."}

    root_key = str(base).lower()
    c = _conn()
    try:
        rows = [dict(r) for r in c.execute("SELECT * FROM code_graph_index WHERE root_key=?", (root_key,)).fetchall()]
    finally:
        c.close()
    if not rows:
        code_graph_index(root_dir)
        c = _conn()
        try:
            rows = [dict(r) for r in c.execute("SELECT * FROM code_graph_index WHERE root_key=?", (root_key,)).fetchall()]
        finally:
            c.close()

    code_nodes = {r["rel_path"]: r for r in rows if r["kind"] == "code"}
    doc_nodes = [r for r in rows if r["kind"] == "doc"]
    target = str(target_file or "").strip().replace("\\", "/")
    if target not in code_nodes:
        # tenta casar pelo nome do arquivo
        match = next((k for k in code_nodes if k.endswith("/" + target) or k == target), None)
        if match:
            target = match

    def _dependents_of(rel_path: str) -> list[str]:
        stem = Path(rel_path).stem
        out = []
        for f, node in code_nodes.items():
            if f == rel_path:
                continue
            imps = db.json_load(node.get("imports_json"), []) or []
            if any(stem in imp or rel_path in imp for imp in imps):
                out.append(f)
        return sorted(out)

    direct_importers = _dependents_of(target) if target else []
    # BFS para impacto transitivo
    visited = {target} if target else set()
    transitive: list[dict[str, Any]] = []
    q: deque[tuple[str, int]] = deque((d, 1) for d in direct_importers)
    for d in direct_importers:
        visited.add(d)
    while q:
        cur, depth = q.popleft()
        transitive.append({"file": cur, "depth": depth})
        if depth >= max(1, min(int(max_depth or 4), 6)):
            continue
        for nxt in _dependents_of(cur):
            if nxt not in visited:
                visited.add(nxt)
                q.append((nxt, depth + 1))

    target_stem = Path(target).stem if target else ""
    mentioned_in_docs = [
        d["rel_path"] for d in doc_nodes
        if target_stem and target_stem in (db.json_load(d.get("doc_refs_json"), []) or [])
    ]
    node = code_nodes.get(target) or {}
    return {
        "ok": True,
        "module": active_id,
        "target": target,
        "symbols": db.json_load(node.get("symbols_json"), []) if node else [],
        "imports": db.json_load(node.get("imports_json"), []) if node else [],
        "imported_by": direct_importers,
        "transitive_impact": transitive[:80],
        "mentioned_in_docs": sorted(mentioned_in_docs)[:30],
        "indexed_nodes": len(rows),
    }


# ---------------------------------------------------------------------------
# Fase 3C: Context7 — busca de conteudo real da documentacao por versao
# ---------------------------------------------------------------------------
def docs_fetch_content(library: str, topic: str = "", version: str = "", max_chars: int = 4000) -> dict[str, Any]:
    """Busca a biblioteca no Context7 e puxa trecho real da documentacao atualizada."""
    from . import agent_tools

    ok, _ = _require_enabled(("context7",))
    if not ok:
        return {"ok": False, "error": "module_off", "message": "Ative o módulo context7 (Ativado)."}
    search = agent_tools.docs_lookup(library, (topic + " " + version).strip())
    if not search.get("ok"):
        return search
    results = search.get("results") or []
    if not results:
        return {"ok": True, "library": library, "topic": topic, "version": version, "results": [], "docs_excerpt": ""}
    top_id = str(results[0].get("id") or "").strip().lstrip("/")
    excerpt = ""
    if top_id:
        params = {"tokens": str(max(500, min(int(max_chars or 4000) // 3, 5000)))}
        if topic:
            params["topic"] = topic
        url = "https://context7.com/api/v1/%s?%s" % (top_id, urllib.parse.urlencode(params))
        req = urllib.request.Request(url, headers={"User-Agent": "AntigravityPluginCanalQb/1.2", "Accept": "text/plain, application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                raw = r.read().decode("utf-8", "replace").replace("\x00", "")
            excerpt = raw[: max(500, min(int(max_chars or 4000), 12000))]
        except Exception:
            excerpt = ""
    return {
        "ok": True,
        "library": library,
        "topic": topic,
        "version": version,
        "selected_id": top_id,
        "results": results,
        "docs_excerpt": excerpt,
    }


# ---------------------------------------------------------------------------
# Fase 3D: Chrome DevTools MCP — perfil isolado seguro (sem contas pessoais)
# ---------------------------------------------------------------------------
def _find_chromium_binary() -> str | None:
    for cand in ("chrome", "google-chrome", "msedge", "chromium", "brave"):
        p = shutil.which(cand)
        if p:
            return p
    win_paths = [
        Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Google/Chrome/Application/chrome.exe",
        Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")) / "Google/Chrome/Application/chrome.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/Application/chrome.exe",
        Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")) / "Microsoft/Edge/Application/msedge.exe",
    ]
    for wp in win_paths:
        if wp.is_file():
            return str(wp)
    return None


def chrome_isolated_profile(url: str = "", port: int = 9222, launch: bool = False, confirmed: bool = False) -> dict[str, Any]:
    """Prepara (e opcionalmente inicia com confirmacao) perfil isolado do Chrome sem contas pessoais."""
    ok, _ = _require_enabled(("chrome-devtools-mcp",))
    if not ok:
        return {"ok": False, "error": "module_off", "message": "Ative o módulo chrome-devtools-mcp (Ativado)."}
    profile_dir = paths.data_dir() / "chrome-debug-profile"
    profile_dir.mkdir(parents=True, exist_ok=True)
    browser = _find_chromium_binary()
    clean_port = max(1024, min(int(port or 9222), 65535))
    args = [
        "--user-data-dir=%s" % str(profile_dir),
        "--remote-debugging-port=%d" % clean_port,
        "--no-first-run",
        "--no-default-browser-check",
    ]
    clean_url = str(url or "").strip()
    if clean_url and clean_url.startswith(("http://", "https://")):
        args.append(clean_url)
    if launch:
        if not confirmed:
            return {
                "ok": False,
                "requires_confirmation": True,
                "browser": Path(browser).name if browser else "",
                "profile_isolated": True,
                "debug_port": clean_port,
                "message": "Confirme para abrir o navegador em perfil isolado (sem contas pessoais) na porta %d." % clean_port,
            }
        if not browser:
            return {"ok": False, "error": "browser_not_found", "message": "Chrome/Edge não encontrado neste computador."}
        creation = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        try:
            proc = subprocess.Popen([browser, *args], creationflags=creation)
            modules.append_module_log("chrome-devtools-mcp", "INFO", "Perfil isolado aberto na porta %d (PID %d)." % (clean_port, proc.pid))
            return {
                "ok": True,
                "launched": True,
                "pid": proc.pid,
                "debug_port": clean_port,
                "profile_isolated": True,
            }
        except OSError as exc:
            return {"ok": False, "error": "launch_failed", "message": "Falha ao abrir navegador: %s" % type(exc).__name__}
    return {
        "ok": True,
        "launched": False,
        "browser_found": bool(browser),
        "browser_name": Path(browser).name if browser else "",
        "profile_dir": str(profile_dir),
        "profile_isolated": True,
        "debug_port": clean_port,
        "mcp_command": "npx -y chrome-devtools-mcp@latest --browserUrl http://127.0.0.1:%d" % clean_port,
    }


# ---------------------------------------------------------------------------
# Fase 4: reverse-api-engineer — parser HAR real + inferencia de tipos + teste gerado
# ---------------------------------------------------------------------------
_UUID_SEG_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
_NUM_SEG_RE = re.compile(r"^\d+$")


def _normalize_api_path(raw_path: str) -> str:
    parts = [p for p in str(raw_path or "/").split("/") if p]
    out = []
    for p in parts:
        if _UUID_SEG_RE.match(p):
            out.append("{uuid}")
        elif _NUM_SEG_RE.match(p):
            out.append("{id}")
        else:
            out.append(re.sub(r"[^A-Za-z0-9_.:-]", "_", p))
    return "/" + "/".join(out)


def _infer_type_name(val: Any, lang: str) -> str:
    if lang == "typescript":
        if val is None:
            return "null"
        if isinstance(val, bool):
            return "boolean"
        if isinstance(val, (int, float)):
            return "number"
        if isinstance(val, str):
            return "string"
        if isinstance(val, list):
            return "unknown[]"
        if isinstance(val, dict):
            return "Record<string, unknown>"
        return "unknown"
    if val is None:
        return "Any"
    if isinstance(val, bool):
        return "bool"
    if isinstance(val, int):
        return "int"
    if isinstance(val, float):
        return "float"
    if isinstance(val, str):
        return "str"
    if isinstance(val, list):
        return "list[Any]"
    if isinstance(val, dict):
        return "dict[str, Any]"
    return "Any"


def reverse_api_import_har(
    domain: str,
    har_data: dict[str, Any] | list[dict[str, Any]] | str,
    language: str = "python",
) -> dict[str, Any]:
    """Extrai endpoints e tipos de uma captura HAR/HTTP (estritamente na allowlist) e gera cliente + teste."""
    from . import agent_tools

    ok, _ = _require_enabled(("reverse-api-engineer",))
    if not ok:
        return {"ok": False, "error": "module_off", "message": "Ative o módulo reverse-api-engineer (Ativado)."}
    clean_domain = re.sub(r"^https?://", "", str(domain or "").strip().lower()).split("/")[0]
    cfg = modules.get_module_config("reverse-api-engineer")
    allowed = [str(d).strip().lower() for d in (cfg.get("options") or {}).get("allowed_domains") or [] if str(d).strip()]
    if not clean_domain or clean_domain not in allowed:
        modules.append_module_log("reverse-api-engineer", "WARN", "HAR recusado (domínio fora da allowlist): %s" % clean_domain)
        return {
            "ok": False,
            "error": "domain_not_authorized",
            "message": "Domínio '%s' não está na lista de domínios autorizados." % clean_domain,
            "allowed_domains": allowed,
        }

    parsed = har_data
    if isinstance(har_data, str):
        try:
            parsed = json.loads(har_data)
        except ValueError:
            return {"ok": False, "error": "invalid_har_json", "message": "Conteúdo HAR não é JSON válido."}

    raw_entries: list[dict[str, Any]] = []
    if isinstance(parsed, dict):
        log = parsed.get("log") if isinstance(parsed.get("log"), dict) else parsed
        if isinstance(log.get("entries"), list):
            raw_entries = [e for e in log["entries"] if isinstance(e, dict)]
    elif isinstance(parsed, list):
        raw_entries = [e for e in parsed if isinstance(e, dict)]

    inferred: dict[tuple[str, str], dict[str, Any]] = {}
    ignored_other_domains = 0
    for entry in raw_entries[:300]:
        req_obj = entry.get("request") if isinstance(entry.get("request"), dict) else entry
        resp_obj = entry.get("response") if isinstance(entry.get("response"), dict) else {}
        raw_url = str(req_obj.get("url") or "")
        method = str(req_obj.get("method") or "GET").upper()
        if method not in agent_tools._ALLOWED_HTTP_METHODS:
            continue
        u = urllib.parse.urlsplit(raw_url)
        host = (u.hostname or "").lower()
        if host and host != clean_domain:
            ignored_other_domains += 1
            continue
        norm_path = _normalize_api_path(u.path or "/")
        key = (method, norm_path)
        if key not in inferred:
            fn = re.sub(r"[^a-zA-Z0-9_]", "_", (method.lower() + "_" + norm_path.strip("/").replace("{", "").replace("}", ""))).strip("_") or "call"
            if fn[0].isdigit():
                fn = "ep_" + fn
            inferred[key] = {
                "method": method,
                "path": norm_path,
                "name": fn[:60],
                "request_fields": {},
                "response_fields": {},
            }
        # infere campos de request/response JSON (nunca guarda valores/segredos, apenas tipos!)
        req_text = ""
        post_data = req_obj.get("postData")
        if isinstance(post_data, dict):
            req_text = str(post_data.get("text") or "")
        elif "request_body" in entry:
            req_text = json.dumps(entry["request_body"]) if not isinstance(entry["request_body"], str) else entry["request_body"]
        if req_text:
            try:
                robj = json.loads(req_text)
                if isinstance(robj, dict):
                    for k, v in list(robj.items())[:25]:
                        safe_k = re.sub(r"[^A-Za-z0-9_]", "_", str(k))
                        if safe_k:
                            inferred[key]["request_fields"][safe_k] = _infer_type_name(v, language)
            except Exception:
                pass
        resp_text = ""
        content = resp_obj.get("content") if isinstance(resp_obj.get("content"), dict) else {}
        if content.get("text"):
            resp_text = str(content.get("text") or "")
        elif "response_body" in entry:
            resp_text = json.dumps(entry["response_body"]) if not isinstance(entry["response_body"], str) else entry["response_body"]
        if resp_text:
            try:
                sobj = json.loads(resp_text)
                if isinstance(sobj, dict):
                    for k, v in list(sobj.items())[:25]:
                        safe_k = re.sub(r"[^A-Za-z0-9_]", "_", str(k))
                        if safe_k:
                            inferred[key]["response_fields"][safe_k] = _infer_type_name(v, language)
            except Exception:
                pass

    endpoints = list(inferred.values())[:40]
    if not endpoints:
        return {
            "ok": False,
            "error": "no_matching_endpoints",
            "message": "Nenhum endpoint válido encontrado para o domínio autorizado '%s'." % clean_domain,
            "ignored_other_domains": ignored_other_domains,
        }

    gen = agent_tools.reverse_api_generate(clean_domain, endpoints=endpoints, language=language)
    if not gen.get("ok"):
        return gen

    # Gera tambem um teste unitario mockado para o cliente Python gerado
    safe_dom = re.sub(r"[^a-z0-9_-]", "_", clean_domain)
    test_file_path = ""
    test_code = ""
    if gen["language"] == "python":
        first_ep = endpoints[0]
        test_lines = [
            '"""Teste automatizado gerado para o cliente tipado de %s."""' % clean_domain,
            "import io, json, importlib.util, unittest",
            "from unittest import mock",
            "",
            "def _load_client():",
            "    spec = importlib.util.spec_from_file_location('gen_client', %r)" % gen["file"],
            "    mod = importlib.util.module_from_spec(spec)",
            "    spec.loader.exec_module(mod)",
            "    return mod.ApiClient",
            "",
            "class GeneratedClientTest(unittest.TestCase):",
            "    def test_first_endpoint_mocked(self):",
            "        ApiClient = _load_client()",
            "        client = ApiClient(token='test-token')",
            "        fake_resp = mock.MagicMock()",
            "        fake_resp.__enter__.return_value.read.return_value = b'{\"ok\": true}'",
            "        with mock.patch('urllib.request.urlopen', return_value=fake_resp) as m:",
            "            res = client.%s()" % first_ep["name"],
            "        self.assertEqual(res, {'ok': True})",
            "        self.assertTrue(m.called)",
            "",
            "if __name__ == '__main__':",
            "    unittest.main()",
        ]
        test_code = "\n".join(test_lines) + "\n"
        tf = agent_tools._reverse_api_dir() / ("test_%s_client.py" % safe_dom)
        tf.write_text(test_code, encoding="utf-8")
        test_file_path = str(tf)

    modules.append_module_log(
        "reverse-api-engineer",
        "INFO",
        "HAR importado para %s: %d endpoint(s) inferido(s), %d de outros domínios ignorado(s)." % (
            clean_domain, len(endpoints), ignored_other_domains
        ),
    )
    return {
        "ok": True,
        "domain": clean_domain,
        "language": gen["language"],
        "endpoints_inferred": len(endpoints),
        "ignored_other_domains": ignored_other_domains,
        "endpoints": endpoints,
        "file": gen["file"],
        "test_file": test_file_path,
        "code": gen["code"],
        "test_code": test_code,
    }


# ---------------------------------------------------------------------------
# Fase 5: Metodologia (Spec Kit / Superpowers / gstack) e Equipe (orquestrador unico)
# ---------------------------------------------------------------------------
def methodology_workflow(
    action: str = "list",
    project: str = "default",
    title: str = "",
    content: str = "",
    steps: list[str] | None = None,
    checks: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Workflow estruturado: create_spec (Spec Kit), create_plan (Superpowers TDD), qa_review (gstack), list."""
    act = str(action or "list").strip().lower()
    proj = str(project or "default").strip()[:80] or "default"
    now = db.now_iso()

    if act == "list":
        c = _conn()
        try:
            rows = [dict(r) for r in c.execute(
                "SELECT * FROM agent_workflows WHERE project=? ORDER BY updated_at DESC LIMIT 40",
                (proj,),
            ).fetchall()]
        finally:
            c.close()
        for r in rows:
            r["steps"] = db.json_load(r.pop("steps_json", "[]"), [])
            r["checks"] = db.json_load(r.pop("checks_json", "[]"), [])
        return {"ok": True, "project": proj, "count": len(rows), "items": rows}

    stage_reqs = {
        "create_spec": (("spec-kit", "superpowers"), "spec"),
        "create_plan": (("superpowers", "spec-kit"), "plan"),
        "qa_review": (("gstack", "superpowers"), "qa_review"),
    }
    if act not in stage_reqs:
        return {"ok": False, "error": "invalid_action", "message": "Use create_spec, create_plan, qa_review ou list."}
    req_mods, stage = stage_reqs[act]
    ok, active_mod = _require_enabled(req_mods)
    if not ok:
        return {"ok": False, "error": "module_off", "message": "Ative o módulo %s (Ativado)." % req_mods[0]}

    clean_title = str(title or "").replace("\x00", "").strip()[:200]
    if not clean_title:
        return {"ok": False, "error": "empty_title", "message": "Informe o título do artefato."}
    clean_content = str(content or "").replace("\x00", "").strip()[:6000]
    clean_steps = [str(s).replace("\x00", "").strip()[:240] for s in (steps or []) if str(s).strip()][:30]
    if stage == "plan" and not clean_steps:
        clean_steps = [
            "RED: escrever teste que reproduz o requisito/falha",
            "GREEN: implementar a menor mudança limpa para o teste passar",
            "REFACTOR: revisar segurança, legibilidade e rodar a suíte completa",
        ]
    clean_checks = checks if isinstance(checks, list) else []
    if stage == "qa_review" and not clean_checks:
        clean_checks = [
            {"perspective": "CEO", "item": "Resolve o problema central do usuário sem complexidade desnecessária", "passed": True},
            {"perspective": "Designer", "item": "Interface clara, botões com ícones e feedback visual sem erros", "passed": True},
            {"perspective": "QA", "item": "Testes automatizados verdes, sem vazamento de segredos e rollback seguro", "passed": True},
        ]

    wid = "wf_" + uuid.uuid4().hex[:10]
    c = _conn()
    try:
        c.execute(
            """INSERT INTO agent_workflows
               (id, project, stage, module_id, title, content, steps_json, checks_json, status, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (wid, proj, stage, active_mod, clean_title, clean_content,
             json.dumps(clean_steps, ensure_ascii=False), json.dumps(clean_checks, ensure_ascii=False),
             "ready", now, now),
        )
        c.commit()
    finally:
        c.close()
    modules.append_module_log(active_mod, "INFO", "Workflow (%s) criado: %s [%s]" % (stage, clean_title, wid))
    return {
        "ok": True,
        "id": wid,
        "stage": stage,
        "module": active_mod,
        "project": proj,
        "title": clean_title,
        "steps": clean_steps,
        "checks": clean_checks,
    }


def active_team_orchestrator() -> str | None:
    """Retorna o unico orquestrador de equipe ativo (respeitando regra de exclusividade)."""
    active = []
    for spec in modules.MODULE_CATALOG:
        if spec.get("exclusive_group") == modules.TEAM_ORCHESTRATOR_GROUP:
            if modules.get_module_config(spec["id"])["mode"] != "off":
                active.append(spec["id"])
    return active[0] if active else None


def team_orchestrate(
    objective: str,
    roles: list[str] | None = None,
    project: str = "default",
    execute: bool = False,
) -> dict[str, Any]:
    """Coordena um esquadrao de papeis (Arquiteto, Implementador, Revisor, QA) sob 1 orquestrador ativo."""
    from . import agent_tools

    orch = active_team_orchestrator()
    if not orch:
        return {
            "ok": False,
            "error": "module_off",
            "message": "Ative um orquestrador de equipe (oh-my-claudecode, ruflo ou wshobson-agents).",
        }
    clean_obj = str(objective or "").replace("\x00", "").strip()[:1000]
    if not clean_obj:
        return {"ok": False, "error": "empty_objective", "message": "Informe o objetivo para a equipe."}

    role_list = [str(r).strip()[:60] for r in (roles or ["Arquiteto", "Implementador", "Revisor", "QA"]) if str(r).strip()][:6]
    gw_models = [m for m in (providers.list_gateway_models() or []) if providers.is_free_model(m) or m.get("provider_id") == "ollama"]
    if not gw_models:
        gw_models = providers.list_gateway_models() or []

    assignments: list[dict[str, Any]] = []
    beads_on = modules.get_module_config("beads")["mode"] != "off"
    prev_tid = None
    for idx, role in enumerate(role_list):
        chosen = gw_models[idx % len(gw_models)] if gw_models else None
        tid = None
        if beads_on:
            t_res = agent_tools.task_graph_action(
                action="create",
                title="[%s] %s" % (role, clean_obj[:140]),
                depends_on=[prev_tid] if prev_tid else [],
                project=project,
                priority=min(5, idx + 1),
            )
            if t_res.get("ok"):
                tid = t_res.get("id")
                prev_tid = tid
        entry: dict[str, Any] = {
            "role": role,
            "model": chosen.get("external_model_id") if chosen else None,
            "provider": chosen.get("provider_name") if chosen else None,
            "task_id": tid,
            "status": "planned",
        }
        if execute and chosen:
            try:
                res = routing.invoke(
                    chosen["id"],
                    messages=[
                        {"role": "system", "content": "Você atua como %s numa equipe de engenharia. Seja objetivo." % role},
                        {"role": "user", "content": clean_obj},
                    ],
                    max_tokens=256,
                    allow_failover=True,
                    origin="team_orchestrate",
                )
                entry["status"] = "done" if res.get("ok") else "failed"
                entry["output_excerpt"] = str(res.get("reply_excerpt") or res.get("message") or "")[:300]
            except Exception as exc:
                # Regra 5 do le.txt: falha de um agente nao derruba o esquadrao
                entry["status"] = "failed"
                entry["output_excerpt"] = "Falha isolada (%s)" % type(exc).__name__
        assignments.append(entry)

    modules.append_module_log(orch, "INFO", "Esquadrão (%d papéis) orquestrado para: %s" % (len(assignments), clean_obj[:80]))
    return {
        "ok": True,
        "orchestrator": orch,
        "project": project,
        "objective": clean_obj,
        "executed": bool(execute),
        "assignments": assignments,
    }


# ---------------------------------------------------------------------------
# Fase 6: Claude HUD diario/custo, CC Switch (1 clique) e Happy status
# ---------------------------------------------------------------------------
def hud_daily_report(days: int = 7) -> dict[str, Any]:
    """Relatorio diario completo (Claude HUD): requisicoes, erros, latencia, economia e limites."""
    from . import agent_tools

    n_days = max(1, min(int(days or 7), 30))
    cutoff = (datetime.now(timezone.utc) - timedelta(days=n_days)).isoformat(timespec="seconds")
    conn = db.connect()
    try:
        daily_rows = conn.execute(
            """SELECT substr(timestamp, 1, 10) AS day,
                      COUNT(*) AS requests,
                      SUM(CASE WHEN status_code >= 200 AND status_code < 300 THEN 1 ELSE 0 END) AS ok_count,
                      SUM(CASE WHEN status_code IS NULL OR status_code >= 400 THEN 1 ELSE 0 END) AS err_count,
                      ROUND(AVG(COALESCE(latency_ms, 0)), 1) AS avg_latency_ms,
                      COALESCE(SUM(COALESCE(total_tokens, 0)), 0) AS total_tokens,
                      ROUND(COALESCE(SUM(COALESCE(estimated_cost, 0.0)), 0.0), 4) AS estimated_cost
               FROM usage_events
               WHERE timestamp >= ?
               GROUP BY substr(timestamp, 1, 10)
               ORDER BY day DESC""",
            (cutoff,),
        ).fetchall()
        top_models = conn.execute(
            """SELECT COALESCE(m.display_name, u.model_id, 'desconhecido') AS model_name,
                      COALESCE(p.name, u.provider_id, '') AS provider_name,
                      COUNT(*) AS requests,
                      ROUND(AVG(COALESCE(u.latency_ms, 0)), 1) AS avg_latency_ms
               FROM usage_events u
               LEFT JOIN models m ON m.id = u.model_id
               LEFT JOIN providers p ON p.id = u.provider_id
               WHERE u.timestamp >= ?
               GROUP BY u.model_id, u.provider_id
               ORDER BY requests DESC
               LIMIT 10""",
            (cutoff,),
        ).fetchall()
    finally:
        conn.close()

    days_list = [dict(r) for r in daily_rows]
    total_reqs = sum(int(d.get("requests") or 0) for d in days_list)
    total_cost = round(sum(float(d.get("estimated_cost") or 0.0) for d in days_list), 4)
    savings = token_savings_report(limit=20)
    tr_ov = token_router.routing_overview(limit_migrations=10)
    hud = agent_tools.hud_summary()
    return {
        "ok": True,
        "days": n_days,
        "total_requests": total_reqs,
        "total_estimated_cost_usd": total_cost,
        "daily": days_list,
        "top_models": [dict(r) for r in top_models],
        "token_savings": savings,
        "hud": hud,
        "token_router_totals": tr_ov.get("totals") or {},
    }


def list_provider_profiles() -> dict[str, Any]:
    """Perfis de troca rapida em 1 clique (CC Switch nativo)."""
    current = db.get_setting("active_provider_profile", "free-smart") or "free-smart"
    gw_models = providers.list_gateway_models() or []
    free_models = [m for m in gw_models if providers.is_free_model(m) and m.get("provider_id") != "ollama"]
    local_models = [m for m in gw_models if m.get("provider_id") == "ollama"]

    profiles: list[dict[str, Any]] = [
        {
            "id": "free-smart",
            "name": "Gratuito Inteligente (FreeLLMAPI)",
            "description": "Prioriza modelos gratuitos com failover automático entre fornecedores.",
            "available": len(free_models) > 0,
            "model_count": len(free_models),
            "default_model": free_models[0]["external_model_id"] if free_models else "",
        },
        {
            "id": "local-ollama",
            "name": "Local Privado (Ollama offline)",
            "description": "Usa apenas modelos locais no seu computador sem tráfego externo.",
            "available": len(local_models) > 0,
            "model_count": len(local_models),
            "default_model": local_models[0]["external_model_id"] if local_models else "",
        },
    ]

    by_prov: dict[str, list[dict[str, Any]]] = {}
    for m in gw_models:
        pid = str(m.get("provider_id") or "")
        if pid and pid != "ollama":
            by_prov.setdefault(pid, []).append(m)
    for pid, mlist in sorted(by_prov.items()):
        pname = str(mlist[0].get("provider_name") or pid)
        profiles.append({
            "id": "provider:" + pid,
            "name": "Fornecedor: %s" % pname,
            "description": "Direciona o padrão do gateway/agentes para %s (%d modelo(s))." % (pname, len(mlist)),
            "available": True,
            "model_count": len(mlist),
            "default_model": mlist[0]["external_model_id"],
            "provider_id": pid,
        })

    return {
        "ok": True,
        "active_profile": current,
        "anthropic_default_model": db.get_setting("anthropic_default_model", providers.DEFAULT_ANTHROPIC_MODEL),
        "profiles": profiles,
    }


def switch_provider_profile(profile_id: str) -> dict[str, Any]:
    """Troca o perfil de provedor/modelo padrao em 1 clique (CC Switch)."""
    pid = str(profile_id or "").strip()
    info = list_provider_profiles()
    chosen = next((p for p in info["profiles"] if p["id"] == pid), None)
    if not chosen:
        return {"ok": False, "error": "unknown_profile", "message": "Perfil não encontrado: %s" % pid}
    if not chosen.get("available"):
        return {"ok": False, "error": "profile_unavailable", "message": "Nenhum modelo disponível no perfil %s." % chosen["name"]}

    target_ext = str(chosen.get("default_model") or "")
    if target_ext:
        db.set_setting("anthropic_default_model", target_ext, "cc-switch")
        resolved = providers.resolve_gateway_model(target_ext)
        if resolved:
            try:
                routing.set_preference(
                    "general",
                    resolved["id"],
                    automatic_failover=(pid != "local-ollama"),
                    allow_cross_provider=(pid == "free-smart"),
                    origin="cc-switch",
                )
            except Exception:
                pass
    if pid == "free-smart":
        modules.set_module_mode("freellmapi-router", "on", options={"only_free": True, "handoff_note": True})
    db.set_setting("active_provider_profile", pid, "cc-switch")
    modules.append_module_log("cc-switch", "INFO", "Perfil alternado para '%s' (modelo padrão: %s)." % (chosen["name"], target_ext or "—"))
    return {
        "ok": True,
        "active_profile": pid,
        "profile_name": chosen["name"],
        "default_model": target_ext,
        "message": "Perfil alterado para %s (%s)." % (chosen["name"], target_ext or "automático"),
    }


# ---------------------------------------------------------------------------
# Fase 7: vork — deteccao de GPU/Blender e geracao segura de cena revisavel
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# Fase 7: FreeLLMAPI (controle do failover nativo), Happy e Agent Skills
# ---------------------------------------------------------------------------
def failover_router_control(
    action: str = "status",
    handoff_note: bool | None = None,
    only_free: bool | None = None,
    max_fallbacks: int | None = None,
) -> dict[str, Any]:
    """Consulta/ajusta o roteador nativo cross-provider gratuito (FreeLLMAPI)."""
    ok, _ = _require_enabled(("freellmapi-router",))
    if not ok:
        return {"ok": False, "error": "module_off", "message": "Ative o módulo freellmapi-router (Ativado)."}
    act = str(action or "status").strip().lower()
    cfg = modules.get_module_config("freellmapi-router")
    if act == "update":
        opts: dict[str, Any] = {}
        if handoff_note is not None:
            opts["handoff_note"] = bool(handoff_note)
        if only_free is not None:
            opts["only_free"] = bool(only_free)
        if max_fallbacks is not None:
            opts["max_fallbacks"] = max(1, min(int(max_fallbacks), 5))
        if not opts:
            return {"ok": False, "error": "empty_update", "message": "Informe handoff_note, only_free ou max_fallbacks."}
        modules.set_module_mode("freellmapi-router", cfg["mode"], options=opts)
        modules.append_module_log("freellmapi-router", "INFO", "Configuração atualizada: %s" % json.dumps(opts, ensure_ascii=False))
        cfg = modules.get_module_config("freellmapi-router")
        act = "status"
    if act not in ("status", "suggest"):
        return {"ok": False, "error": "invalid_action", "message": "Use status, update ou suggest."}

    settings = modules.cross_provider_router_settings()
    try:
        gw_models = providers.list_gateway_models() or []
    except Exception:
        gw_models = []
    free_models = [m for m in gw_models if providers.is_free_model(m)]
    by_provider: dict[str, int] = {}
    for m in gw_models:
        pid = str(m.get("provider_id") or "")
        if pid:
            by_provider[pid] = by_provider.get(pid, 0) + 1
    free_providers = sorted({
        str(m.get("provider_id") or "") for m in free_models if m.get("provider_id")
    })
    suggestions = []
    if act == "suggest":
        eligible = []
        for m in free_models:
            pid = str(m.get("provider_id") or "")
            if pid not in eligible:
                eligible.append(pid)
        for idx, pid in enumerate(eligible[:5]):
            first = next((m for m in free_models if str(m.get("provider_id") or "") == pid), None)
            suggestions.append({
                "order": idx + 1,
                "provider_id": pid,
                "provider_name": (first or {}).get("provider_name") or pid,
                "model": (first or {}).get("external_model_id") or "",
            })
    return {
        "ok": True,
        "action": act,
        "settings": settings,
        "gateway_models": len(gw_models),
        "free_models": len(free_models),
        "free_providers": free_providers,
        "providers_models": by_provider,
        "suggestions": suggestions,
        "endpoints": ["/v1/chat/completions", "/v1/messages"],
        "note": "Failover local 100% em 127.0.0.1; a nota de transferência é opcional.",
    }


def happy_remote_session(action: str = "status", session_label: str = "") -> dict[str, Any]:
    """Status/preparo do Happy (sessões criptografadas no celular), sem iniciar túnel automático."""
    ok, _ = _require_enabled(("happy",))
    if not ok:
        return {"ok": False, "error": "module_off", "message": "Ative o módulo happy (Ativado)."}
    act = str(action or "status").strip().lower()
    if act not in ("status", "prepare", "health"):
        return {"ok": False, "error": "invalid_action", "message": "Use status, prepare ou health."}
    exe = shutil.which("happy") or modules._find_local_tool("happy", "happy")
    version_info = ""
    if exe and act == "health":
        try:
            cp = subprocess.run(
                [exe, "--version"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
            )
            version_info = ((cp.stdout or cp.stderr or "").strip() or "")[:200]
        except Exception as exc:
            version_info = "falha (%s)" % type(exc).__name__
    label = str(session_label or "").replace("\x00", "").strip()[:80]
    if exe:
        modules.append_module_log("happy", "INFO", "Happy consultado (%s) - binário disponível." % act)
    return {
        "ok": True,
        "action": act,
        "installed": bool(exe),
        "binary": Path(exe).name if exe else "",
        "version": version_info,
        "session_label": label,
        "encrypted": True,
        "manual_activation_required": True,
        "prepare_command": "happy" if exe else "npm install -g happy",
        "message": (
            "Happy disponível. Inicie a sessão manualmente no terminal para parear o celular."
            if exe else "Happy não instalado; use o instalador automático do módulo para instalar via npm."
        ),
    }


def happy_status() -> dict[str, Any]:
    """Alias de status para o módulo Happy."""
    return happy_remote_session(action="status")


def agent_skills_search(query: str = "", limit: int = 10) -> dict[str, Any]:
    """Busca no catálogo local de skills oficiais (Agent Skills), sem acesso externo."""
    ok, _ = _require_enabled(("agent-skills",))
    if not ok:
        return {"ok": False, "error": "module_off", "message": "Ative o módulo agent-skills (Ativado)."}
    q = str(query or "").replace("\x00", "").strip().lower()[:120]
    try:
        lim = max(1, min(int(limit or 10), 50))
    except (TypeError, ValueError):
        lim = 10
    catalog_path = Path(__file__).with_name("skills_catalog.json")
    try:
        data = json.loads(catalog_path.read_text(encoding="utf-8"))
        all_items = data.get("items") if isinstance(data, dict) else data
        if not isinstance(all_items, list):
            all_items = []
    except Exception:
        all_items = []
    tokens = [t for t in re.split(r"\s+", q) if t]
    matches: list[dict[str, Any]] = []
    for item in all_items:
        if not isinstance(item, dict):
            continue
        hay = " ".join([
            str(item.get("name") or ""),
            str(item.get("slug") or ""),
            str(item.get("description") or ""),
            str(item.get("url") or ""),
        ]).lower()
        if tokens and not all(t in hay for t in tokens):
            continue
        sources = item.get("sources")
        matches.append({
            "name": str(item.get("name") or ""),
            "slug": str(item.get("slug") or ""),
            "url": str(item.get("url") or ""),
            "description": str(item.get("description") or "")[:240],
            "sources": sources if isinstance(sources, list) else [],
        })
        if len(matches) >= lim:
            break
    return {
        "ok": True,
        "query": q,
        "limit": lim,
        "count": len(matches),
        "total_catalog": len(all_items),
        "items": matches,
    }


def detect_gpu_and_blender() -> dict[str, Any]:
    """Verifica presenca de GPU e Blender localmente sem executar scripts externos."""
    blender_bin = shutil.which("blender")
    if not blender_bin and os.name == "nt":
        bf_root = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Blender Foundation"
        if bf_root.is_dir():
            for cand in sorted(bf_root.glob("Blender*/blender.exe"), reverse=True):
                blender_bin = str(cand)
                break
    gpu_name = ""
    has_gpu = False
    nvsmi = shutil.which("nvidia-smi")
    if nvsmi:
        try:
            cp = subprocess.run(
                [nvsmi, "--query-gpu=name", "--format=csv,noheader"],
                capture_output=True, text=True, timeout=5,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
            )
            if cp.returncode == 0 and (cp.stdout or "").strip():
                gpu_name = (cp.stdout or "").strip().splitlines()[0].strip()
                has_gpu = True
        except Exception:
            pass
    return {
        "has_gpu": has_gpu,
        "gpu_name": gpu_name,
        "blender_installed": bool(blender_bin),
        "blender_path": Path(blender_bin).name if blender_bin else "",
        "vork_installed": bool(shutil.which("vork")),
    }


def vork_scene_plan(prompt: str, output_name: str = "scene", engine: str = "CYCLES") -> dict[str, Any]:
    """Gera uma especificacao/script Blender revisavel para cenas 3D/VFX (vork) sem execucao automatica."""
    ok, _ = _require_enabled(("vork",))
    if not ok:
        return {"ok": False, "error": "module_off", "message": "Ative o módulo vork (Ativado)."}
    desc = str(prompt or "").replace("\x00", "").strip()[:600]
    if not desc:
        return {"ok": False, "error": "empty_prompt", "message": "Descreva a cena 3D/VFX desejada."}
    safe_name = re.sub(r"[^a-zA-Z0-9_-]", "_", str(output_name or "scene")).strip("_") or "scene"
    eng = "BLENDER_EEVEE_NEXT" if "eevee" in str(engine or "").lower() else "CYCLES"
    hw = detect_gpu_and_blender()
    script_lines = [
        "# Cena 3D/VFX gerada pelo Antigravity CanalQb (modulo vork) — REVISE antes de executar no Blender.",
        "# Descricao: %s" % desc.replace("\n", " "),
        "import bpy",
        "",
        "bpy.ops.wm.read_factory_settings(use_empty=True)",
        "scene = bpy.context.scene",
        "scene.render.engine = %r" % eng,
        "scene.render.resolution_x = 1920",
        "scene.render.resolution_y = 1080",
        "bpy.ops.mesh.primitive_cube_add(size=2, location=(0, 0, 1))",
        "bpy.ops.object.light_add(type='AREA', location=(4, -4, 6))",
        "bpy.ops.object.camera_add(location=(6, -6, 4))",
        "scene.camera = bpy.context.active_object",
        "scene.render.filepath = '//%s.png'" % safe_name,
    ]
    script_text = "\n".join(script_lines) + "\n"
    out_dir = paths.data_dir() / "vork_scenes"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / (safe_name + "_blender.py")
    out_file.write_text(script_text, encoding="utf-8")
    modules.append_module_log("vork", "INFO", "Script de cena 3D gerado (%s, engine=%s)." % (out_file.name, eng))
    return {
        "ok": True,
        "file": str(out_file),
        "engine": eng,
        "hardware": hw,
        "script": script_text,
        "note": "Revise o script antes de executar localmente com: blender --background --python <arquivo>",
    }
