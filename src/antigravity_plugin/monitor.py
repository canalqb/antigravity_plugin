"""Monitoramento local de agentes, modelos, erros de carregamento e scripts.

Registra eventos seguros (nunca segredos) em SQLite, gera uma leitura em linguagem
natural do que esta acontecendo, permite exportar/limpar o log e montar o texto
de relatorio por e-mail.
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
from datetime import datetime, timezone
from typing import Any

from . import db, paths

VALID_KINDS = ("request", "error", "script", "agent", "model", "gateway", "loading", "system")
VALID_SEVERITIES = ("info", "warn", "error")
MAX_MESSAGE_LEN = 600
MAX_DETAIL_LEN = 3000
MAX_PROMPT_LEN = 200
MAX_EVENTS_RETURNED = 500
DEFAULT_LIMIT = 200
MAX_STORED_EVENTS = 5000

_LOCK = threading.RLock()
_INITIALIZED_PATHS: set[str] = set()

_SECRET_PATTERNS = [
    re.compile(r"(?i)\b(?:sk-[A-Za-z0-9_-]{12,}|nvapi-[A-Za-z0-9_-]{12,}|ghp_[A-Za-z0-9]{16,}"
               r"|cfat_[A-Za-z0-9_-]{16,}|AIza[A-Za-z0-9_-]{20,}|xox[baprs]-[A-Za-z0-9-]{12,}"
               r"|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,})"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(r"(?i)\b(?:authorization|x-api-key|api[-_]?key|x-auth-token|cookie|set-cookie)\s*[:=]\s*\S+"),
    re.compile(r"(?i)\b(?:dpapi|lkey:v1|b64):[A-Za-z0-9+/=_-]{8,}"),
    re.compile(r"(?i)\b(?:password|passwd|senha|secret|token)\s*[:=]\s*['\"]?[^\s'\",;]{4,}"),
    re.compile(r"\b[A-Za-z0-9_-]{40,}\b"),
]
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_ANGLE_RE = re.compile(r"[<>]")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS monitor_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT NOT NULL,
            kind TEXT NOT NULL DEFAULT 'system',
            severity TEXT NOT NULL DEFAULT 'info',
            agent TEXT NOT NULL DEFAULT '',
            model_id TEXT NOT NULL DEFAULT '',
            model_name TEXT NOT NULL DEFAULT '',
            provider_id TEXT NOT NULL DEFAULT '',
            provider_name TEXT NOT NULL DEFAULT '',
            status_code INTEGER,
            latency_ms INTEGER,
            message TEXT NOT NULL DEFAULT '',
            detail_safe TEXT NOT NULL DEFAULT '',
            request_id TEXT NOT NULL DEFAULT '',
            prompt_summary TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS idx_monitor_events_ts ON monitor_events(timestamp DESC, id DESC);
        CREATE INDEX IF NOT EXISTS idx_monitor_events_sev ON monitor_events(severity);
        CREATE INDEX IF NOT EXISTS idx_monitor_events_agent ON monitor_events(agent);
        CREATE INDEX IF NOT EXISTS idx_monitor_events_kind ON monitor_events(kind);
        """
    )


def _connect() -> sqlite3.Connection:
    db.init_db()
    conn = db.connect()
    key = str(paths.db_path())
    if key not in _INITIALIZED_PATHS:
        _ensure_schema(conn)
        _INITIALIZED_PATHS.add(key)
    return conn


def reset_schema_cache() -> None:
    """Usado em testes quando o diretorio de dados muda."""
    with _LOCK:
        _INITIALIZED_PATHS.clear()


def sanitize_text(text: Any, max_len: int = MAX_DETAIL_LEN, strip_angles: bool = False) -> str:
    """Remove segredos conhecidos, caracteres de controle e limita o tamanho."""
    s = str(text if text is not None else "")
    if not s:
        return ""
    for pat in _SECRET_PATTERNS:
        s = pat.sub("[redigido]", s)
    s = _CTRL_RE.sub(" ", s)
    s = re.sub(r"[ \t]+", " ", s).strip()
    if strip_angles:
        s = _ANGLE_RE.sub("(", s)
    if max_len and len(s) > max_len:
        s = s[: max(0, max_len - 3)].rstrip() + "..."
    return s


def _normalize_severity(value: Any) -> str:
    s = str(value or "info").strip().lower()
    if s in ("warning", "warn", "aviso"):
        return "warn"
    if s in ("err", "failure", "falha", "critico", "critical"):
        return "error"
    return s if s in VALID_SEVERITIES else "info"


def _normalize_kind(value: Any) -> str:
    s = str(value or "system").strip().lower()
    return s if s in VALID_KINDS else "system"


def record_event(
    kind: str = "system",
    severity: str = "info",
    agent: str = "",
    model_id: str = "",
    model_name: str = "",
    provider_id: str = "",
    provider_name: str = "",
    status_code: int | None = None,
    latency_ms: int | None = None,
    message: str = "",
    detail: str = "",
    request_id: str = "",
    prompt_summary: str = "",
) -> int | None:
    """Grava um evento de monitoramento. Nunca lanca excecao para nao quebrar requests."""
    try:
        clean_kind = _normalize_kind(kind)
        clean_sev = _normalize_severity(severity)
        clean_agent = sanitize_text(agent, 120)
        clean_model_id = sanitize_text(model_id, 160)
        clean_model_name = sanitize_text(model_name, 200)
        clean_provider_id = sanitize_text(provider_id, 160)
        clean_provider_name = sanitize_text(provider_name, 200)
        clean_msg = sanitize_text(message, MAX_MESSAGE_LEN)
        clean_detail = sanitize_text(detail, MAX_DETAIL_LEN)
        clean_req = sanitize_text(request_id, 120)
        clean_prompt = sanitize_text(prompt_summary, MAX_PROMPT_LEN)
        try:
            sc = int(status_code) if status_code is not None else None
        except (TypeError, ValueError):
            sc = None
        try:
            lat = max(0, int(latency_ms)) if latency_ms is not None else None
        except (TypeError, ValueError):
            lat = None
        with _LOCK:
            conn = _connect()
            try:
                cur = conn.execute(
                    """INSERT INTO monitor_events(
                        timestamp, kind, severity, agent, model_id, model_name,
                        provider_id, provider_name, status_code, latency_ms,
                        message, detail_safe, request_id, prompt_summary
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        _now_iso(), clean_kind, clean_sev, clean_agent, clean_model_id, clean_model_name,
                        clean_provider_id, clean_provider_name, sc, lat,
                        clean_msg, clean_detail, clean_req, clean_prompt,
                    ),
                )
                new_id = int(cur.lastrowid)
                # Mantem o log limitado a MAX_STORED_EVENTS para nao crescer indefinidamente.
                conn.execute(
                    """DELETE FROM monitor_events WHERE id NOT IN (
                        SELECT id FROM monitor_events ORDER BY id DESC LIMIT ?
                    )""",
                    (MAX_STORED_EVENTS,),
                )
                conn.commit()
                return new_id
            finally:
                conn.close()
    except Exception:
        return None


def log_request(
    agent: str,
    model_name: str = "",
    provider_name: str = "",
    status_code: int | None = None,
    latency_ms: int | None = None,
    message: str = "",
    prompt_summary: str = "",
    detail: str = "",
    severity: str = "info",
    model_id: str = "",
    provider_id: str = "",
    request_id: str = "",
) -> int | None:
    return record_event(
        kind="request" if (status_code is None or int(status_code) < 300) else "error",
        severity=severity if (status_code is None or int(status_code) < 300) else "error",
        agent=agent,
        model_id=model_id,
        model_name=model_name,
        provider_id=provider_id,
        provider_name=provider_name,
        status_code=status_code,
        latency_ms=latency_ms,
        message=message,
        detail=detail,
        request_id=request_id,
        prompt_summary=prompt_summary,
    )


def log_error(
    message: str,
    detail: str = "",
    agent: str = "Gateway",
    kind: str = "error",
    model_name: str = "",
    provider_name: str = "",
    status_code: int | None = None,
    latency_ms: int | None = None,
    prompt_summary: str = "",
    severity: str = "error",
) -> int | None:
    return record_event(
        kind=kind,
        severity=severity,
        agent=agent,
        model_name=model_name,
        provider_name=provider_name,
        status_code=status_code,
        latency_ms=latency_ms,
        message=message,
        detail=detail,
        prompt_summary=prompt_summary,
    )


def log_script_error(message: str, detail: str = "", agent: str = "Servidor local") -> int | None:
    return record_event(kind="script", severity="error", agent=agent, message=message, detail=detail)


def infer_agent_from_headers(headers: Any, path: str = "") -> str:
    """Identifica o agente/cliente por cabecalhos HTTP e rota."""
    def _get(name: str) -> str:
        try:
            if hasattr(headers, "get"):
                v = headers.get(name)
                if v:
                    return str(v)
                # case-insensitive em dict comum
                for k, vv in headers.items():
                    if str(k).lower() == name.lower():
                        return str(vv)
        except Exception:
            pass
        return ""

    ua = _get("User-Agent").lower()
    x_client = _get("X-CQb-Client").lower()
    x_agent = _get("X-Agent").lower()
    x_title = _get("X-Title").lower()
    blob = " ".join([ua, x_client, x_agent, x_title])
    if "opencode" in blob:
        return "OpenCode"
    if "claude" in blob or "anthropic" in blob or _get("anthropic-version") or path.startswith("/v1/messages"):
        return "Claude Code"
    if "antigravity" in blob or "agy" in blob:
        return "Antigravity IDE"
    if "cursor" in blob:
        return "Cursor"
    if "windsurf" in blob or "codeium" in blob:
        return "Windsurf"
    if "gemini" in blob:
        return "Gemini CLI"
    if "codex" in blob or "openai" in blob:
        return "Codex"
    if "cline" in blob:
        return "Cline"
    if "kilo" in blob:
        return "Kilo Code"
    if "qwen" in blob:
        return "Qwen Code"
    if "workbuddy" in blob:
        return "WorkBuddy AI"
    if "codebuddy" in blob:
        return "CodeBuddy"
    if "python" in blob or "httpx" in blob or "curl" in blob or "node" in blob or "undici" in blob:
        return "Cliente local"
    if "mozilla" in blob:
        return "UI (navegador)"
    return "Gateway"


def _text_from_content(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                if block.get("type") in (None, "text", "input_text") and block.get("text"):
                    parts.append(str(block.get("text")))
                elif block.get("content"):
                    parts.append(_text_from_content(block.get("content")))
        return " ".join(parts)
    if isinstance(content, dict):
        return _text_from_content(content.get("text") or content.get("content") or "")
    return ""


def extract_prompt_summary(body: Any, max_len: int = MAX_PROMPT_LEN) -> str:
    """Extrai um resumo seguro da ultima mensagem do usuario (leitura de prompt)."""
    try:
        if not isinstance(body, dict):
            return ""
        text = ""
        msgs = body.get("messages")
        if isinstance(msgs, list):
            for m in reversed(msgs):
                if isinstance(m, dict) and str(m.get("role") or "").lower() == "user":
                    text = _text_from_content(m.get("content"))
                    if text.strip():
                        break
        if not text:
            for key in ("prompt", "input", "query", "text"):
                if body.get(key):
                    text = _text_from_content(body.get(key))
                    if text.strip():
                        break
        if not text and isinstance(body.get("system"), str):
            text = ""
        text = re.sub(r"\s+", " ", text).strip()
        return sanitize_text(text, max_len)
    except Exception:
        return ""


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "timestamp": row["timestamp"],
        "kind": row["kind"],
        "severity": row["severity"],
        "agent": row["agent"],
        "model_id": row["model_id"],
        "model_name": row["model_name"],
        "provider_id": row["provider_id"],
        "provider_name": row["provider_name"],
        "status_code": row["status_code"],
        "latency_ms": row["latency_ms"],
        "message": row["message"],
        "detail_safe": row["detail_safe"],
        "request_id": row["request_id"],
        "prompt_summary": row["prompt_summary"],
    }


def list_events(
    limit: int = DEFAULT_LIMIT,
    severity: str = "",
    agent: str = "",
    kind: str = "",
    q: str = "",
) -> list[dict[str, Any]]:
    try:
        lim = max(1, min(int(limit or DEFAULT_LIMIT), MAX_EVENTS_RETURNED))
    except (TypeError, ValueError):
        lim = DEFAULT_LIMIT
    sev = str(severity or "").strip().lower()
    ag = str(agent or "").strip().lower()
    kd = str(kind or "").strip().lower()
    query = str(q or "").strip().lower()
    sql = "SELECT * FROM monitor_events"
    clauses: list[str] = []
    args: list[Any] = []
    if sev:
        clauses.append("LOWER(severity)=?")
        args.append(sev)
    if ag:
        clauses.append("LOWER(agent)=?")
        args.append(ag)
    if kd:
        clauses.append("LOWER(kind)=?")
        args.append(kd)
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(lim)
    with _LOCK:
        conn = _connect()
        try:
            rows = conn.execute(sql, args).fetchall()
        finally:
            conn.close()
    out = [_row_to_dict(r) for r in rows]
    if query:
        terms = [t for t in re.split(r"\s+", query) if t]
        filtered = []
        for ev in out:
            hay = " ".join([
                ev.get("agent", ""), ev.get("model_name", ""), ev.get("provider_name", ""),
                ev.get("message", ""), ev.get("detail_safe", ""), ev.get("prompt_summary", ""),
                ev.get("kind", ""), ev.get("severity", ""),
            ]).lower()
            if all(t in hay for t in terms):
                filtered.append(ev)
        out = filtered
    return out


def _count_events() -> dict[str, int]:
    with _LOCK:
        conn = _connect()
        try:
            total = int(conn.execute("SELECT COUNT(*) FROM monitor_events").fetchone()[0])
            errors = int(conn.execute("SELECT COUNT(*) FROM monitor_events WHERE severity='error'").fetchone()[0])
            warnings = int(conn.execute("SELECT COUNT(*) FROM monitor_events WHERE severity='warn'").fetchone()[0])
            requests = int(conn.execute("SELECT COUNT(*) FROM monitor_events WHERE kind='request'").fetchone()[0])
        finally:
            conn.close()
    return {"total_events": total, "errors": errors, "warnings": warnings, "requests": requests}


def _usage_stats() -> dict[str, Any]:
    out: dict[str, Any] = {"recent": [], "total": 0, "avg_latency_ms": None, "by_model": []}
    try:
        conn = db.connect()
        try:
            total = int(conn.execute("SELECT COUNT(*) FROM usage_events").fetchone()[0])
            avg_row = conn.execute(
                "SELECT AVG(latency_ms) FROM usage_events WHERE latency_ms IS NOT NULL AND latency_ms > 0"
            ).fetchone()
            rows = conn.execute(
                """SELECT u.timestamp, u.provider_id, u.model_id, u.status_code, u.latency_ms,
                          u.error_category, u.failover_attempt,
                          m.external_model_id, m.display_name, p.name AS provider_name
                   FROM usage_events u
                   LEFT JOIN models m ON m.id=u.model_id
                   LEFT JOIN providers p ON p.id=u.provider_id
                   ORDER BY u.id DESC LIMIT 100"""
            ).fetchall()
        finally:
            conn.close()
        out["total"] = total
        out["avg_latency_ms"] = round(float(avg_row[0]), 1) if avg_row and avg_row[0] is not None else None
        out["recent"] = [dict(r) for r in rows]
    except Exception:
        pass
    return out


def _collect_agents() -> list[dict[str, Any]]:
    agents: list[dict[str, Any]] = []
    try:
        from . import editors
        for app in editors.ai_apps_state():
            if app.get("detected") or app.get("integrated"):
                agents.append({
                    "id": app.get("id") or "",
                    "name": app.get("name") or app.get("id") or "",
                    "vendor": app.get("vendor") or "",
                    "kind": app.get("kind") or "",
                    "detected": bool(app.get("detected")),
                    "integrated": bool(app.get("integrated")),
                    "source": "editors",
                })
    except Exception:
        pass
    try:
        from . import opencode_integration
        oc = opencode_integration.state()
        if oc.get("detected") or oc.get("integrated"):
            if not any(a.get("id") == "opencode" for a in agents):
                agents.append({
                    "id": "opencode",
                    "name": "OpenCode",
                    "vendor": "OpenCode",
                    "kind": "Agente CLI",
                    "detected": bool(oc.get("detected")),
                    "integrated": bool(oc.get("integrated")),
                    "source": "opencode",
                })
    except Exception:
        pass
    return agents


def _collect_module_warnings(limit_modules: int = 30) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    try:
        from . import modules
        data = modules.list_modules()
        items = [m for m in (data.get("items") or []) if m.get("mode") == "on"]
        for m in items[:limit_modules]:
            try:
                lines = modules.read_module_logs(m["id"], limit=40)
            except Exception:
                lines = []
            for line in reversed(lines):
                up = line.upper()
                if "| WARN " in up or "| ERROR" in up or "| ERR  " in up:
                    out.append({
                        "module_id": m["id"],
                        "module_name": m.get("name") or m["id"],
                        "line": sanitize_text(line, 400),
                    })
                    break
    except Exception:
        pass
    return out


def _collect_notifications() -> list[dict[str, Any]]:
    try:
        from . import notifications
        return notifications.list_notifications(limit=30)
    except Exception:
        return []


def _collect_hud() -> dict[str, Any]:
    try:
        from . import agent_tools
        return agent_tools.hud_summary()
    except Exception:
        return {}


def _collect_smtp() -> dict[str, Any]:
    try:
        from . import user_reports
        return user_reports.smtp_status()
    except Exception:
        return {"configured": False, "source": ""}


def summary(events: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    counts = _count_events()
    evs = events if events is not None else list_events(limit=MAX_EVENTS_RETURNED)
    agents_map: dict[str, dict[str, Any]] = {}
    models_map: dict[str, dict[str, Any]] = {}
    latencies: list[int] = []
    last_error_at = ""
    for ev in evs:
        ag = ev.get("agent") or ""
        if ag:
            entry = agents_map.setdefault(ag, {"name": ag, "count": 0, "errors": 0, "last_at": ""})
            entry["count"] += 1
            if ev.get("severity") == "error":
                entry["errors"] += 1
            if ev.get("timestamp") and ev["timestamp"] > entry["last_at"]:
                entry["last_at"] = ev["timestamp"]
        mn = ev.get("model_name") or ev.get("model_id") or ""
        if mn:
            key = mn + "|" + (ev.get("provider_name") or "")
            entry = models_map.setdefault(key, {
                "model_name": mn, "provider_name": ev.get("provider_name") or "",
                "count": 0, "errors": 0, "last_at": "",
            })
            entry["count"] += 1
            if ev.get("severity") == "error":
                entry["errors"] += 1
            if ev.get("timestamp") and ev["timestamp"] > entry["last_at"]:
                entry["last_at"] = ev["timestamp"]
        if ev.get("latency_ms") is not None:
            try:
                latencies.append(int(ev["latency_ms"]))
            except (TypeError, ValueError):
                pass
        if ev.get("severity") == "error" and ev.get("timestamp"):
            if ev["timestamp"] > last_error_at:
                last_error_at = ev["timestamp"]
    active_agents = sorted(agents_map.values(), key=lambda x: (-x["count"], x["name"]))
    models_used = sorted(models_map.values(), key=lambda x: (-x["count"], x["model_name"]))
    avg_lat = round(sum(latencies) / len(latencies), 1) if latencies else None
    usage = _usage_stats()
    if avg_lat is None and usage.get("avg_latency_ms") is not None:
        avg_lat = usage["avg_latency_ms"]
    return {
        **counts,
        "active_agents": active_agents,
        "models_used": models_used,
        "avg_latency_ms": avg_lat,
        "last_error_at": last_error_at,
        "usage_total": usage.get("total", 0),
        "detected_agents": _collect_agents(),
        "notifications": _collect_notifications(),
        "module_warnings": _collect_module_warnings(),
        "hud": _collect_hud(),
        "smtp": _collect_smtp(),
    }


def prompt_reading(summary_data: dict[str, Any], events: list[dict[str, Any]]) -> str:
    """Gera uma leitura em linguagem natural do que esta acontecendo no monitoramento."""
    lines: list[str] = []
    total = int(summary_data.get("total_events") or 0)
    errors = int(summary_data.get("errors") or 0)
    warnings = int(summary_data.get("warnings") or 0)
    requests = int(summary_data.get("requests") or 0)
    if total == 0:
        lines.append(
            "Ainda nao ha eventos de monitoramento registrados. Assim que um agente (Antigravity, Claude Code, "
            "OpenCode etc.) fizer uma requisicao ao gateway local ou ocorrer um erro de carregamento/script, "
            "os detalhes aparecem aqui."
        )
    else:
        health = "sem erros criticos registrados"
        if errors > 0:
            health = "%d erro(s) registrado(s)" % errors
        elif warnings > 0:
            health = "%d aviso(s) registrado(s)" % warnings
        lines.append(
            "Ha %d evento(s) no monitoramento: %d requisicao(oes) ao gateway, %d erro(s) e %d aviso(s) — %s."
            % (total, requests, errors, warnings, health)
        )
    agents = summary_data.get("active_agents") or []
    if agents:
        top = ", ".join("%s (%d evento(s))" % (a["name"], a["count"]) for a in agents[:5])
        lines.append("Agentes com atividade recente: %s." % top)
    detected = summary_data.get("detected_agents") or []
    if detected:
        names = ", ".join(a["name"] for a in detected[:8])
        lines.append("Agentes/ferramentas detectados neste computador: %s." % names)
    models = summary_data.get("models_used") or []
    if models:
        mtop = ", ".join(
            "%s%s (%d uso(s))" % (
                m["model_name"],
                (" via " + m["provider_name"]) if m.get("provider_name") else "",
                m["count"],
            )
            for m in models[:5]
        )
        lines.append("Modelos mais usados: %s." % mtop)
    avg_lat = summary_data.get("avg_latency_ms")
    if avg_lat is not None:
        lines.append("Latencia media recente: %.0f ms." % float(avg_lat))
    err_events = [e for e in events if e.get("severity") == "error"]
    if err_events:
        latest = err_events[0]
        who = latest.get("agent") or "Gateway"
        what = latest.get("message") or "Erro sem descricao"
        lines.append("Ultimo erro (%s): %s — %s." % (fmt_time(latest.get("timestamp")), who, what))
        if len(err_events) > 1:
            lines.append("Existem mais %d erro(s) anteriores listados abaixo." % (len(err_events) - 1))
    warn_events = [e for e in events if e.get("severity") == "warn"]
    if warn_events and not err_events:
        latest_w = warn_events[0]
        lines.append(
            "Ultimo aviso (%s): %s — %s."
            % (fmt_time(latest_w.get("timestamp")), latest_w.get("agent") or "Gateway", latest_w.get("message") or "")
        )
    mod_warn = summary_data.get("module_warnings") or []
    if mod_warn:
        lines.append(
            "Modulos ativos com avisos recentes: %s."
            % ", ".join("%s" % w["module_name"] for w in mod_warn[:5])
        )
    notifs = [n for n in (summary_data.get("notifications") or []) if not n.get("resolved_at")]
    if notifs:
        lines.append("Ha %d notificacao(oes) pendente(s) na central de notificacoes." % len(notifs))
    if errors == 0 and warnings == 0 and total > 0:
        lines.append("O gateway e os agentes estao respondendo normalmente.")
    elif errors > 0:
        lines.append(
            "Sugestao: exporte o log ou use 'Reportar por e-mail' para enviar este resumo ao suporte; "
            "confira tambem tokens e o modelo selecionado na aba Modelos."
        )
    return "\n".join(lines)


def fmt_time(iso_value: Any) -> str:
    if not iso_value:
        return "—"
    try:
        dt = datetime.fromisoformat(str(iso_value).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone().strftime("%d/%m/%Y %H:%M:%S")
    except Exception:
        return str(iso_value)


def dashboard(
    severity: str = "",
    agent: str = "",
    kind: str = "",
    q: str = "",
    limit: int = DEFAULT_LIMIT,
) -> dict[str, Any]:
    events = list_events(limit=limit, severity=severity, agent=agent, kind=kind, q=q)
    all_recent = list_events(limit=MAX_EVENTS_RETURNED)
    sum_data = summary(all_recent)
    reading = prompt_reading(sum_data, events if events else all_recent)
    agents = sorted({e["agent"] for e in all_recent if e.get("agent")})
    models = sorted({e["model_name"] for e in all_recent if e.get("model_name")})
    return {
        "generated_at": _now_iso(),
        "product": paths.PRODUCT_NAME,
        "version": paths.version(),
        "summary": sum_data,
        "reading": reading,
        "events": events,
        "filters": {
            "severity": severity or "",
            "agent": agent or "",
            "kind": kind or "",
            "q": q or "",
            "limit": limit,
        },
        "agents": agents,
        "models": models,
        "smtp_configured": bool((sum_data.get("smtp") or {}).get("configured")),
    }


def export_log(
    fmt: str = "json",
    severity: str = "",
    agent: str = "",
    kind: str = "",
    q: str = "",
    limit: int = MAX_EVENTS_RETURNED,
) -> tuple[bytes, str, str]:
    """Devolve (bytes, filename, content_type) do log de monitoramento sanitizado."""
    fmt_norm = "txt" if str(fmt or "").strip().lower() in ("txt", "text", "log") else "json"
    events = list_events(limit=limit, severity=severity, agent=agent, kind=kind, q=q)
    all_recent = list_events(limit=MAX_EVENTS_RETURNED)
    sum_data = summary(all_recent)
    reading = prompt_reading(sum_data, events if events else all_recent)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    if fmt_norm == "json":
        payload = {
            "generated_at": _now_iso(),
            "product": paths.PRODUCT_NAME,
            "version": paths.version(),
            "summary": sum_data,
            "reading": reading,
            "events": events,
        }
        raw = json.dumps(payload, ensure_ascii=False, indent=2, default=str).encode("utf-8")
        return raw, "monitor-log-%s.json" % stamp, "application/json; charset=utf-8"
    lines = [
        "Antigravity plugin canalqb — Log de monitoramento",
        "Gerado em: %s" % fmt_time(_now_iso()),
        "Versao: %s" % paths.version(),
        "",
        "== Leitura do que esta acontecendo ==",
        reading,
        "",
        "== Resumo ==",
        "Eventos: %d | Requisicoes: %d | Erros: %d | Avisos: %d"
        % (sum_data.get("total_events", 0), sum_data.get("requests", 0),
           sum_data.get("errors", 0), sum_data.get("warnings", 0)),
        "",
        "== Eventos (%d) ==" % len(events),
    ]
    for ev in events:
        parts = [
            fmt_time(ev.get("timestamp")),
            str(ev.get("severity") or "info").upper(),
            str(ev.get("kind") or ""),
            str(ev.get("agent") or "—"),
        ]
        if ev.get("model_name"):
            parts.append("modelo=%s" % ev["model_name"])
        if ev.get("provider_name"):
            parts.append("provedor=%s" % ev["provider_name"])
        if ev.get("status_code") is not None:
            parts.append("http=%s" % ev["status_code"])
        if ev.get("latency_ms") is not None:
            parts.append("latencia=%sms" % ev["latency_ms"])
        lines.append(" | ".join(parts))
        lines.append("  Mensagem: %s" % (ev.get("message") or ""))
        if ev.get("prompt_summary"):
            lines.append("  Prompt: %s" % ev["prompt_summary"])
        if ev.get("detail_safe"):
            lines.append("  Detalhe: %s" % ev["detail_safe"])
    raw = ("\n".join(lines) + "\n").encode("utf-8")
    return raw, "monitor-log-%s.txt" % stamp, "text/plain; charset=utf-8"


def clear_logs() -> int:
    with _LOCK:
        conn = _connect()
        try:
            cur = conn.execute("DELETE FROM monitor_events")
            deleted = int(cur.rowcount or 0)
            conn.commit()
            return deleted
        finally:
            conn.close()


def report_text_for_email(max_len: int | None = None) -> str:
    """Monta um texto seguro (sem <> nem segredos) para envio por e-mail."""
    try:
        from . import user_reports
        limit = int(max_len or user_reports.MAX_DESCRIPTION)
    except Exception:
        limit = int(max_len or 3000)
    events = list_events(limit=60)
    sum_data = summary(list_events(limit=MAX_EVENTS_RETURNED))
    reading = prompt_reading(sum_data, events)
    header = [
        "Resumo automatico do Monitoramento - %s v%s" % (paths.PRODUCT_NAME, paths.version()),
        "Gerado em: %s" % fmt_time(_now_iso()),
        "Eventos: %d | Requisicoes: %d | Erros: %d | Avisos: %d"
        % (sum_data.get("total_events", 0), sum_data.get("requests", 0),
           sum_data.get("errors", 0), sum_data.get("warnings", 0)),
        "",
        "Leitura do que esta acontecendo:",
        reading,
        "",
        "Ultimos eventos:",
    ]
    lines = list(header)
    for ev in events:
        model = (" | modelo=" + ev["model_name"]) if ev.get("model_name") else ""
        prov = (" | provedor=" + ev["provider_name"]) if ev.get("provider_name") else ""
        status = (" | HTTP " + str(ev["status_code"])) if ev.get("status_code") is not None else ""
        lat = (" | %sms" % ev["latency_ms"]) if ev.get("latency_ms") is not None else ""
        lines.append(
            "[%s] %s %s | %s%s%s%s%s | %s"
            % (
                fmt_time(ev.get("timestamp")),
                str(ev.get("severity") or "info").upper(),
                ev.get("kind") or "",
                ev.get("agent") or "—",
                model, prov, status, lat,
                ev.get("message") or "",
            )
        )
        if ev.get("prompt_summary"):
            lines.append("  prompt: %s" % ev["prompt_summary"])
        if ev.get("detail_safe"):
            lines.append("  detalhe: %s" % ev["detail_safe"])
    text = "\n".join(lines)
    text = sanitize_text(text, limit + 50, strip_angles=True)
    if len(text) > limit:
        text = text[: max(0, limit - 3)].rstrip() + "..."
    return text
