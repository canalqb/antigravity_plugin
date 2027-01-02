"""Servidor HTTP local da interface (Provedores e Modelos) em 127.0.0.1."""
from __future__ import annotations

import json
import mimetypes
import os
import socket
import sys
import threading
import time
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from . import agent_tools, anthropic_bridge, db, modules, monitor, notifications, paths, presence, probe_support, providers, proxy_manager, routing, startup, user_reports

UI_FILE = Path(__file__).resolve().parent / "ui.html"
MCPS_FILE = Path(__file__).resolve().parent / "mcps_catalog.json"
SKILLS_FILE = Path(__file__).resolve().parent / "skills_catalog.json"
REPORT_COOKIE = "aqb_report_session"
_MCPS_CACHE: dict[str, Any] = {"mtime": None, "data": None}
_MCPS_LOCK = threading.Lock()
_SKILLS_CACHE: dict[str, Any] = {"mtime": None, "data": None}
_SKILLS_LOCK = threading.Lock()


def _load_mcps_catalog() -> dict[str, Any]:
    """Le o catalogo de MCPs uma vez e reaproveita enquanto o arquivo nao muda."""
    try:
        mtime = MCPS_FILE.stat().st_mtime
    except OSError:
        return {"generated_at": "", "sources": [], "total": 0, "items": [], "available": False}
    with _MCPS_LOCK:
        if _MCPS_CACHE["mtime"] == mtime and isinstance(_MCPS_CACHE["data"], dict):
            return _MCPS_CACHE["data"]
        try:
            data = json.loads(MCPS_FILE.read_text(encoding="utf-8"))
        except Exception:
            return {"generated_at": "", "sources": [], "total": 0, "items": [], "available": False}
        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
            return {"generated_at": "", "sources": [], "total": 0, "items": [], "available": False}
        data["available"] = True
        _MCPS_CACHE["mtime"] = mtime
        _MCPS_CACHE["data"] = data
        return data


SKILL_HUBS: list[dict[str, str]] = [
    {"name": "Skills.sh", "url": "https://skills.sh/", "kind": "Skills", "note": "Diretorio aberto de skills para agentes de IA"},
    {"name": "SkillsMP", "url": "https://skillsmp.com/", "kind": "Skills", "note": "Marketplace comunitario de skills"},
    {"name": "LobeHub Skills", "url": "https://lobehub.com/skills", "kind": "Skills", "note": "Catalogo de skills e agentes do ecossistema LobeHub"},
    {"name": "FindSkills", "url": "https://www.findskills.org/", "kind": "Skills", "note": "Buscador de skills e integracoes"},
    {"name": "ClawHub", "url": "https://clawhub.ai/", "kind": "Skills", "note": "Hub de skills e fluxos para agentes"},
    {"name": "AgenticSkills", "url": "https://agenticskills.io/", "kind": "Skills", "note": "Colecao curada de habilidades agenticas"},
    {"name": "Smithery", "url": "https://smithery.ai/", "kind": "MCP", "note": "Registro popular de servidores MCP"},
    {"name": "Claude Skills", "url": "https://claude.com/skills", "kind": "Skills", "note": "Pagina oficial de skills do Claude"},
    {"name": "Anthropic Skills", "url": "https://github.com/anthropics/skills", "kind": "Skills", "note": "Repositorio oficial da Anthropic com skills reutilizaveis"},
    {"name": "Awesome Agent Skills", "url": "https://github.com/VoltAgent/awesome-agent-skills", "kind": "Skills", "note": "Lista curada de skills para agentes"},
    {"name": "Awesome Copilot", "url": "https://github.com/github/awesome-copilot", "kind": "Skills", "note": "Prompts, instrucoes e skills para Copilot e agentes"},
    {"name": "Claude Plugins", "url": "https://claude-plugins.dev/", "kind": "Plugins", "note": "Diretorio de plugins para Claude Code"},
    {"name": "Agensi", "url": "https://www.agensi.io/", "kind": "Skills", "note": "Diretorio de skills e fluxos para agentes"},
    {"name": "SkillHub", "url": "https://skillhub.club/", "kind": "Skills", "note": "Comunidade e repositorio de skills"},
    {"name": "Agent Skills Hub", "url": "https://agentskillshub.top/", "kind": "Skills", "note": "Hub categorizado de agent skills"},
    {"name": "Skills Playground", "url": "https://skillsplayground.com/", "kind": "Skills", "note": "Ambiente para explorar e testar skills"},
    {"name": "AI Skills", "url": "https://aiskills.one/", "kind": "Skills", "note": "Catalogo unificado de skills de IA"},
    {"name": "SkillMD", "url": "https://skillmd.com/", "kind": "Skills", "note": "Diretorio de arquivos SKILL.md prontos"},
    {"name": "MCP Market", "url": "https://mcpmarket.com/", "kind": "MCP", "note": "Marketplace de servidores MCP e skills"},
    {"name": "Skill Sets", "url": "https://skill-sets.md/", "kind": "Skills", "note": "Pacotes combinados de skills em Markdown"},
    {"name": "AITMPL (Templates & MCPs)", "url": "https://www.aitmpl.com/", "kind": "Templates", "note": "Templates prontos de agentes, hooks e MCPs (ex.: github-official)"},
]


_OAUTH_LOCK = threading.Lock()
_OAUTH_DEVICES: dict[str, dict[str, Any]] = {}


def _oauth_base_url(handler: Any) -> str:
    host = (handler.headers.get("Host") or "").strip()
    if host.startswith(("127.0.0.1:", "localhost:", "[::1]:")):
        return "http://" + host
    return "http://127.0.0.1:%d" % proxy_manager.get_web_port()


def _oauth_read_params(handler: Any) -> dict[str, str]:
    length = int(handler.headers.get("Content-Length") or "0")
    raw = handler.rfile.read(min(length, 65536)).decode("utf-8", errors="replace") if length > 0 else ""
    ctype = (handler.headers.get("Content-Type") or "").lower()
    if "application/json" in ctype or raw.lstrip().startswith("{"):
        try:
            data = json.loads(raw) if raw.strip() else {}
            if isinstance(data, dict):
                return {str(k): str(v) for k, v in data.items() if v is not None}
        except Exception:
            pass
    parsed = urllib.parse.parse_qs(raw, keep_blank_values=True)
    return {str(k): str(v[0]) for k, v in parsed.items() if v}


def _load_skills_catalog() -> dict[str, Any]:
    """Le o catalogo de habilidades uma vez e reaproveita enquanto o arquivo nao muda."""
    try:
        mtime = SKILLS_FILE.stat().st_mtime
    except OSError:
        return {"generated_at": "", "sources": [], "total": 0, "items": [], "available": False}
    with _SKILLS_LOCK:
        if _SKILLS_CACHE["mtime"] == mtime and isinstance(_SKILLS_CACHE["data"], dict):
            return _SKILLS_CACHE["data"]
        try:
            data = json.loads(SKILLS_FILE.read_text(encoding="utf-8"))
        except Exception:
            return {"generated_at": "", "sources": [], "total": 0, "items": [], "available": False}
        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
            return {"generated_at": "", "sources": [], "total": 0, "items": [], "available": False}
        data["available"] = True
        _SKILLS_CACHE["mtime"] = mtime
        _SKILLS_CACHE["data"] = data
        return data


def _elapsed_ms(t0: float | None) -> int | None:
    if t0 is None:
        return None
    try:
        return max(0, int((time.time() - t0) * 1000))
    except Exception:
        return None


def _safe_external_url(value: Any) -> str:
    """Aceita apenas URLs HTTP(S) externas bem formadas, sem credenciais ou controles."""
    text = str(value or "").strip()
    if not text or any(ord(c) < 32 for c in text):
        return ""
    try:
        parts = urllib.parse.urlsplit(text)
    except ValueError:
        return ""
    if parts.scheme.lower() not in ("https", "http") or not parts.netloc:
        return ""
    if parts.username or parts.password or not parts.hostname or "." not in parts.hostname:
        return ""
    return text


def _report_error_status(error: str) -> int:
    return {
        "rate_limited": 429,
        "cooldown": 429,
        "email_delivery_failed": 502,
        "unauthenticated": 401,
        "invalid_csrf": 403,
    }.get(error or "", 400)


def _report_public_result(result: dict) -> dict:
    """Filtra a resposta para nunca devolver codigo, token de sessao ou hash."""
    out: dict[str, Any] = {"ok": bool(result.get("ok"))}
    for key in ("message", "error", "expires_in_seconds"):
        if result.get(key) is not None:
            out[key] = result[key]
    return out


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


class Handler(BaseHTTPRequestHandler):
    server_version = "AntigravityPluginCanalqb/1.0"
    disable_nagle_algorithm = True

    def log_message(self, fmt: str, *args: Any) -> None:  # silencioso; logs vao para arquivo proprio
        return

    # ------------------------------------------------------------------ helpers
    ALLOWED_ORIGINS = {
        "https://antigravity.canalqb.com.br",
        "http://antigravity.canalqb.com.br",
    }

    def _cors_headers(self) -> dict:
        origin = self.headers.get("Origin")
        if origin and origin in self.ALLOWED_ORIGINS:
            return {
                "Access-Control-Allow-Origin": origin,
                "Access-Control-Allow-Methods": "GET, POST, PATCH, PUT, DELETE, OPTIONS",
                "Access-Control-Allow-Headers": "Content-Type, X-CSRF-Token",
                "Access-Control-Allow-Credentials": "true",
                "Access-Control-Allow-Private-Network": "true",
                "Access-Control-Expose-Headers": "Content-Disposition",
                "Access-Control-Max-Age": "600",
                "Vary": "Origin",
            }
        return {}

    def do_OPTIONS(self) -> None:  # noqa: N802
        self.send_response(204)
        for k, v in self._cors_headers().items():
            self.send_header(k, v)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _send(self, status: int, body: bytes, content_type: str,
              headers: dict[str, str] | None = None) -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            for k, v in self._cors_headers().items():
                self.send_header(k, v)
            if headers:
                for k, v in headers.items():
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)
            try:
                self.wfile.flush()
            except Exception:
                pass
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            # Cliente fechou a conexao antes de ler a resposta (ex.: timeout do navegador/agente).
            return

    def _json(self, data: Any, status: int = 200, headers: dict[str, str] | None = None) -> None:
        raw = json.dumps(data, ensure_ascii=False, default=str).encode("utf-8")
        self._send(status, raw, "application/json; charset=utf-8", headers)

    def _read_json(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0:
            return {}
        if length > 2 * 1024 * 1024:
            raise ApiError(413, "Corpo muito grande")
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception:
            raise ApiError(400, "JSON invalido")
        return data if isinstance(data, dict) else {}

    @staticmethod
    def _seg(path: str, index: int) -> str:
        parts = [urllib.parse.unquote(p) for p in path.split("/") if p]
        return parts[index] if len(parts) > index else ""

    def _client_ip(self) -> str:
        # Nao confia em X-Forwarded-For: o servidor escuta apenas em loopback.
        try:
            return str(self.client_address[0])
        except Exception:
            return "127.0.0.1"

    def _session_token(self) -> str:
        raw = self.headers.get("Cookie") or ""
        for part in raw.split(";"):
            if "=" not in part:
                continue
            k, v = part.split("=", 1)
            if k.strip() == REPORT_COOKIE:
                return urllib.parse.unquote(v.strip())
        return ""

    def _cookie_secure(self) -> bool:
        proto = (self.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
        # Em loopback HTTP local o cookie precisa funcionar sem TLS; atras de HTTPS ganha Secure.
        return proto == "https"

    def _report_cookie_header(self, token: str, max_age: int) -> dict[str, str]:
        attrs = [
            "%s=%s" % (REPORT_COOKIE, urllib.parse.quote(token, safe="")),
            "Path=/api",
            "HttpOnly",
            "SameSite=Strict",
            "Max-Age=%d" % max_age,
        ]
        if self._cookie_secure():
            attrs.append("Secure")
        return {"Set-Cookie": "; ".join(attrs)}

    def _report_session_headers(self, session: dict, token: str) -> dict[str, str]:
        max_age = max(0, int(user_reports.SESSION_TTL_SECONDS))
        hdrs = self._report_cookie_header(token, max_age)
        hdrs["X-CSRF-Token"] = session.get("csrf_token") or ""
        return hdrs

    # ------------------------------------------------------------------ RELAY (multi-token failover)
    def _send_stream_reply(self, status: int, resp_hdrs: dict[str, str],
                           stream_resp: Any, err_body: bytes | None,
                           monitor_ctx: dict[str, Any] | None = None) -> None:
        skip_resp = {"transfer-encoding", "connection", "keep-alive", "content-encoding"}
        ctx = monitor_ctx or {}
        if stream_resp is not None:
            try:
                self.send_response(status)
                has_ct = False
                for k, v in resp_hdrs.items():
                    if k.lower() in skip_resp:
                        continue
                    if k.lower() == "content-type":
                        has_ct = True
                    self.send_header(k, v)
                if not has_ct:
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Connection", "close")
                self.end_headers()
                reader = getattr(stream_resp, "read1", stream_resp.read)
                while True:
                    chunk = reader(8192)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    self.wfile.flush()
            except (socket.timeout, TimeoutError):
                monitor.record_event(
                    kind="gateway", severity="error",
                    agent=ctx.get("agent") or "Gateway",
                    model_id=ctx.get("model_id") or "", model_name=ctx.get("model_name") or "",
                    provider_id=ctx.get("provider_id") or "", provider_name=ctx.get("provider_name") or "",
                    status_code=status, latency_ms=_elapsed_ms(ctx.get("t0")),
                    message="Tempo esgotado durante o streaming da resposta (o agente pode ficar preso em Working).",
                    prompt_summary=ctx.get("prompt_summary") or "",
                )
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                monitor.record_event(
                    kind="gateway", severity="warn",
                    agent=ctx.get("agent") or "Gateway",
                    model_name=ctx.get("model_name") or "", provider_name=ctx.get("provider_name") or "",
                    status_code=status, latency_ms=_elapsed_ms(ctx.get("t0")),
                    message="Cliente desconectou durante o streaming (resposta interrompida).",
                    prompt_summary=ctx.get("prompt_summary") or "",
                )
            except OSError as exc:
                monitor.record_event(
                    kind="gateway", severity="error",
                    agent=ctx.get("agent") or "Gateway",
                    model_name=ctx.get("model_name") or "", provider_name=ctx.get("provider_name") or "",
                    status_code=status, latency_ms=_elapsed_ms(ctx.get("t0")),
                    message="Erro de rede durante o streaming: %s" % type(exc).__name__,
                    detail=str(exc),
                    prompt_summary=ctx.get("prompt_summary") or "",
                )
            finally:
                try:
                    stream_resp.close()
                except Exception:
                    pass
        else:
            body = err_body if err_body is not None else b""
            ct = "application/json; charset=utf-8"
            for k, v in resp_hdrs.items():
                if k.lower() == "content-type":
                    ct = v
                    break
            self._send(status, body, ct)

    def _relay_reply(self, provider_id: str, subpath: str, method: str,
                     raw_body: bytes | None, timeout: float = 180.0,
                     extra_headers: dict[str, str] | None = None) -> None:
        t0 = time.time()
        incoming = {k: v for k, v in self.headers.items()}
        if extra_headers:
            incoming.update(extra_headers)
        agent = monitor.infer_agent_from_headers(self.headers, "/relay/")
        try:
            status, resp_hdrs, stream_resp, err_body = routing.relay_upstream_open(
                provider_id, subpath, method, raw_body, incoming, timeout=timeout
            )
        except Exception as exc:
            monitor.record_event(
                kind="gateway", severity="error", agent=agent, provider_id=provider_id,
                status_code=502, latency_ms=_elapsed_ms(t0),
                message="Falha no relay para %s: %s" % (provider_id, type(exc).__name__),
                detail=str(exc),
            )
            self._json({"error": "Falha no relay (%s)" % type(exc).__name__}, 502)
            return
        if int(status) >= 300 or stream_resp is None:
            monitor.record_event(
                kind="error", severity="error", agent=agent, provider_id=provider_id,
                status_code=int(status), latency_ms=_elapsed_ms(t0),
                message="Relay %s retornou HTTP %s" % (provider_id, status),
                detail=(err_body or b"").decode("utf-8", "replace")[:400] if err_body else "",
            )
        else:
            monitor.record_event(
                kind="request", severity="info", agent=agent, provider_id=provider_id,
                status_code=int(status), latency_ms=_elapsed_ms(t0),
                message="%s usou relay /%s via %s (HTTP %s)" % (agent, provider_id, method, status),
            )
        self._send_stream_reply(status, resp_hdrs, stream_resp, err_body, monitor_ctx={
            "agent": agent, "provider_id": provider_id, "t0": t0,
        })

    def _handle_relay(self, method: str) -> None:
        parsed = urllib.parse.urlparse(self.path)
        parts = [urllib.parse.unquote(p) for p in parsed.path.split("/") if p]
        if len(parts) < 2 or parts[0] != "relay":
            self._json({"error": "Rota de relay invalida"}, 404)
            return
        provider_id = parts[1]
        subpath = "/".join(parts[2:])
        if parsed.query:
            subpath = (subpath + "?" + parsed.query) if subpath else ("?" + parsed.query)
        raw_body = None
        if method in ("POST", "PUT", "PATCH"):
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            if length > 20 * 1024 * 1024:
                self._json({"error": "Corpo muito grande"}, 413)
                return
            raw_body = self.rfile.read(length) if length > 0 else b""
        self._relay_reply(provider_id, subpath, method, raw_body)

    # ------------------------------------------------------------------ GATEWAY OpenAI unificado (/v1)
    def _handle_v1_models(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(parsed.query)
        anthropic_discovery = qs.get("limit") == ["1000"] or bool(self.headers.get("anthropic-version"))
        if anthropic_discovery:
            self._json({"object": "list", "data": providers.list_anthropic_gateway_models()})
            return
        data = []
        seen = set()
        for m in providers.list_gateway_models():
            mid = m.get("external_model_id") or m.get("id")
            if not mid or mid in seen:
                continue
            seen.add(mid)
            data.append({
                "id": mid,
                "object": "model",
                "created": 0,
                "owned_by": m.get("provider_id"),
                "name": m.get("display_name") or mid,
                "context_window": m.get("context_window"),
                "capabilities": m.get("capabilities") or [],
            })
        self._json({"object": "list", "data": data})

    def _handle_v1_chat(self) -> None:
        t0 = time.time()
        agent = monitor.infer_agent_from_headers(self.headers, "/v1/chat/completions")
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length > 20 * 1024 * 1024:
            self._json({"error": {"message": "Corpo muito grande", "type": "invalid_request_error"}}, 413)
            return
        raw_body = self.rfile.read(length) if length > 0 else b""
        raw_nuls = raw_body.count(b"\x00")
        if raw_nuls:
            raw_body = raw_body.replace(b"\x00", b"")
        try:
            body = json.loads(raw_body.decode("utf-8"))
        except Exception:
            monitor.record_event(
                kind="error", severity="error", agent=agent, status_code=400,
                latency_ms=_elapsed_ms(t0), message="Requisicao /v1/chat/completions com JSON invalido.",
            )
            self._json({"error": {"message": "JSON invalido", "type": "invalid_request_error"}}, 400)
            return
        body, json_nuls = routing.sanitize_nul_chars(body)
        if raw_nuls or json_nuls:
            raw_body = json.dumps(body, ensure_ascii=False).encode("utf-8")
            monitor.record_event(
                kind="gateway", severity="info", agent=agent,
                message="Sanitizado(s) %d caractere(s) NUL (U+0000) no prompt de %s." % (raw_nuls + json_nuls, agent),
            )
        ref = body.get("model") if isinstance(body, dict) else None
        prompt_summary = monitor.extract_prompt_summary(body)
        if not isinstance(ref, str) or not ref.strip():
            monitor.record_event(
                kind="error", severity="warn", agent=agent, status_code=400,
                latency_ms=_elapsed_ms(t0), message="Requisicao sem campo model.",
                prompt_summary=prompt_summary,
            )
            self._json({"error": {"message": "Campo model obrigatorio", "type": "invalid_request_error"}}, 400)
            return
        m = providers.resolve_gateway_model(ref)
        if not m:
            monitor.record_event(
                kind="model", severity="error", agent=agent, model_name=ref, status_code=404,
                latency_ms=_elapsed_ms(t0),
                message="Modelo nao encontrado ou indisponivel: %s" % ref,
                prompt_summary=prompt_summary,
            )
            self._json({"error": {"message": "Modelo nao encontrado ou indisponivel: %s" % ref,
                                  "type": "invalid_request_error", "code": "model_not_found"}}, 404)
            return
        if m.get("thinking_disabled") and m.get("provider_id") in providers.THINKING_DISABLE_PAYLOAD_PROVIDERS:
            merged = dict(body)
            merged.update(providers.THINKING_DISABLE_PAYLOAD)
            raw_body = json.dumps(merged, ensure_ascii=False).encode("utf-8")
        incoming = {k: v for k, v in self.headers.items()}
        model_name = str(m.get("external_model_id") or m.get("display_name") or ref)
        provider_name = str(m.get("provider_name") or m.get("provider_id") or "")
        try:
            status, resp_hdrs, stream_resp, err_body, used = routing.relay_gateway_chat_open(
                m, raw_body, incoming, timeout=routing.GATEWAY_TIMEOUT_SECONDS
            )
        except Exception as exc:
            monitor.record_event(
                kind="gateway", severity="error", agent=agent,
                model_id=str(m.get("id") or ""), model_name=model_name,
                provider_id=str(m.get("provider_id") or ""), provider_name=provider_name,
                status_code=502, latency_ms=_elapsed_ms(t0),
                message="Falha ao chamar o provedor: %s" % type(exc).__name__,
                detail=str(exc), prompt_summary=prompt_summary,
            )
            self._json({"error": {"message": "Falha ao chamar o provedor (%s)" % type(exc).__name__,
                                  "type": "api_error"}}, 502)
            return
        used = used or m
        used_model_name = str(used.get("external_model_id") or used.get("display_name") or model_name)
        used_provider_name = str(used.get("provider_name") or used.get("provider_id") or provider_name)
        latency = _elapsed_ms(t0)
        failover_from = ""
        for hk, hv in (resp_hdrs or {}).items():
            if hk.lower() == "x-cqb-failover-from":
                failover_from = str(hv)
                break
        if int(status) >= 300 or stream_resp is None:
            err_text = (err_body or b"").decode("utf-8", "replace")[:400] if err_body else ""
            monitor.record_event(
                kind="error", severity="error", agent=agent,
                model_id=str(used.get("id") or m.get("id") or ""), model_name=used_model_name,
                provider_id=str(used.get("provider_id") or ""), provider_name=used_provider_name,
                status_code=int(status), latency_ms=latency,
                message="Gateway retornou HTTP %s para %s" % (status, used_model_name),
                detail=err_text, prompt_summary=prompt_summary,
            )
        else:
            msg = "%s usou %s via %s (HTTP %s)" % (agent, used_model_name, used_provider_name or "provedor", status)
            if failover_from:
                msg += " [failover de %s]" % failover_from
            monitor.record_event(
                kind="request", severity="info", agent=agent,
                model_id=str(used.get("id") or m.get("id") or ""), model_name=used_model_name,
                provider_id=str(used.get("provider_id") or ""), provider_name=used_provider_name,
                status_code=int(status), latency_ms=latency, message=msg,
                prompt_summary=prompt_summary,
            )
        self._send_stream_reply(status, resp_hdrs, stream_resp, err_body, monitor_ctx={
            "agent": agent, "model_id": str(used.get("id") or ""), "model_name": used_model_name,
            "provider_id": str(used.get("provider_id") or ""), "provider_name": used_provider_name,
            "prompt_summary": prompt_summary, "t0": t0,
        })

    def _anthropic_error(self, status: int, message: str, err_type: str = "invalid_request_error") -> None:
        self._json({"type": "error", "error": {"type": err_type, "message": message}}, status)

    def _handle_v1_messages(self) -> None:
        """Endpoint Anthropic Messages: o Claude usa o mesmo catalogo e roteamento do gateway."""
        t0 = time.time()
        agent = monitor.infer_agent_from_headers(self.headers, "/v1/messages")
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length > 20 * 1024 * 1024:
            self._anthropic_error(413, "Corpo muito grande")
            return
        raw_body = self.rfile.read(length) if length > 0 else b""
        raw_nuls = raw_body.count(b"\x00")
        if raw_nuls:
            raw_body = raw_body.replace(b"\x00", b"")
        try:
            body = json.loads(raw_body.decode("utf-8"))
        except Exception:
            monitor.record_event(
                kind="error", severity="error", agent=agent, status_code=400,
                latency_ms=_elapsed_ms(t0), message="Requisicao /v1/messages com JSON invalido.",
            )
            self._anthropic_error(400, "JSON invalido")
            return
        body, json_nuls = routing.sanitize_nul_chars(body)
        if raw_nuls or json_nuls:
            monitor.record_event(
                kind="gateway", severity="info", agent=agent,
                message="Sanitizado(s) %d caractere(s) NUL (U+0000) no prompt /v1/messages de %s." % (raw_nuls + json_nuls, agent),
            )
        ref = body.get("model") if isinstance(body, dict) else None
        prompt_summary = monitor.extract_prompt_summary(body)
        if not isinstance(ref, str) or not ref.strip():
            monitor.record_event(
                kind="error", severity="warn", agent=agent, status_code=400,
                latency_ms=_elapsed_ms(t0), message="Requisicao /v1/messages sem campo model.",
                prompt_summary=prompt_summary,
            )
            self._anthropic_error(400, "Campo model obrigatorio")
            return
        m = providers.resolve_gateway_model(ref)
        if not m:
            monitor.record_event(
                kind="model", severity="error", agent=agent, model_name=ref, status_code=404,
                latency_ms=_elapsed_ms(t0),
                message="Modelo nao encontrado ou indisponivel: %s" % ref,
                prompt_summary=prompt_summary,
            )
            self._anthropic_error(404, "Modelo nao encontrado ou indisponivel: %s" % ref)
            return
        openai_body = anthropic_bridge.to_openai(body, m.get("external_model_id") or ref)
        converted = json.dumps(openai_body, ensure_ascii=False).encode("utf-8")
        incoming = {k: v for k, v in self.headers.items()}
        incoming["X-CQb-Model-Id"] = m["id"]
        incoming.pop("Content-Length", None)
        model_name = str(m.get("external_model_id") or m.get("display_name") or ref)
        provider_name = str(m.get("provider_name") or m.get("provider_id") or "")
        try:
            status, resp_hdrs, stream_resp, err_body, used_model = routing.relay_gateway_chat_open(
                m, converted, incoming, timeout=routing.GATEWAY_TIMEOUT_SECONDS
            )
        except Exception as exc:
            monitor.record_event(
                kind="gateway", severity="error", agent=agent,
                model_id=str(m.get("id") or ""), model_name=model_name,
                provider_id=str(m.get("provider_id") or ""), provider_name=provider_name,
                status_code=502, latency_ms=_elapsed_ms(t0),
                message="Falha ao chamar o provedor: %s" % type(exc).__name__,
                detail=str(exc), prompt_summary=prompt_summary,
            )
            self._anthropic_error(502, "Falha ao chamar o provedor (%s)" % type(exc).__name__, "api_error")
            return
        m = used_model or m
        used_model_name = str(m.get("external_model_id") or m.get("display_name") or model_name)
        used_provider_name = str(m.get("provider_name") or m.get("provider_id") or provider_name)
        latency = _elapsed_ms(t0)
        ctype = ""
        for k, v in (resp_hdrs or {}).items():
            if k.lower() == "content-type":
                ctype = str(v).lower()
                break
        if status >= 300 or stream_resp is None:
            raw_err = err_body if err_body is not None else (stream_resp.read() if stream_resp else b"")
            if stream_resp is not None:
                try:
                    stream_resp.close()
                except Exception:
                    pass
            monitor.record_event(
                kind="error", severity="error", agent=agent,
                model_id=str(m.get("id") or ""), model_name=used_model_name,
                provider_id=str(m.get("provider_id") or ""), provider_name=used_provider_name,
                status_code=int(status), latency_ms=latency,
                message="Gateway retornou HTTP %s para %s" % (status, used_model_name),
                detail=(raw_err or b"").decode("utf-8", "replace")[:400],
                prompt_summary=prompt_summary,
            )
            try:
                parsed = json.loads(raw_err.decode("utf-8", "replace"))
                err = parsed.get("error") or parsed
                message = err.get("message") if isinstance(err, dict) else str(parsed)
                err_type = err.get("type") if isinstance(err, dict) else None
            except Exception:
                message = raw_err.decode("utf-8", "replace")[:400] or "Falha no provedor"
                err_type = None
            self._anthropic_error(status, str(message or "Falha no provedor"), err_type or "api_error")
            return
        if "text/event-stream" in ctype:
            monitor.record_event(
                kind="request", severity="info", agent=agent,
                model_id=str(m.get("id") or ""), model_name=used_model_name,
                provider_id=str(m.get("provider_id") or ""), provider_name=used_provider_name,
                status_code=200, latency_ms=latency,
                message="%s usou %s via %s (streaming SSE)" % (agent, used_model_name, used_provider_name or "provedor"),
                prompt_summary=prompt_summary,
            )
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()
            reader = getattr(stream_resp, "read1", stream_resp.read)

            def _chunks():
                while True:
                    piece = reader(8192)
                    if not piece:
                        break
                    yield piece

            try:
                for event in anthropic_bridge.iter_anthropic_sse(_chunks(), m.get("external_model_id") or ref):
                    self.wfile.write(event)
                    self.wfile.flush()
            except (socket.timeout, TimeoutError):
                monitor.record_event(
                    kind="gateway", severity="error", agent=agent,
                    model_id=str(m.get("id") or ""), model_name=used_model_name,
                    provider_id=str(m.get("provider_id") or ""), provider_name=used_provider_name,
                    status_code=200, latency_ms=_elapsed_ms(t0),
                    message="Tempo esgotado durante o streaming SSE do Claude (o agente pode ficar preso em Working).",
                    prompt_summary=prompt_summary,
                )
                try:
                    self.wfile.write(anthropic_bridge.sse_event("error", {"type": "error", "error": {"type": "api_error", "message": "Tempo esgotado no streaming do provedor"}}))
                    self.wfile.write(anthropic_bridge.sse_event("message_stop", {"type": "message_stop"}))
                    self.wfile.flush()
                except Exception:
                    pass
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                monitor.record_event(
                    kind="gateway", severity="warn", agent=agent,
                    model_name=used_model_name, provider_name=used_provider_name,
                    status_code=200, latency_ms=_elapsed_ms(t0),
                    message="Cliente desconectou durante o streaming SSE.",
                    prompt_summary=prompt_summary,
                )
            except OSError as exc:
                monitor.record_event(
                    kind="gateway", severity="error", agent=agent,
                    model_name=used_model_name, provider_name=used_provider_name,
                    status_code=200, latency_ms=_elapsed_ms(t0),
                    message="Erro de rede no streaming SSE: %s" % type(exc).__name__,
                    detail=str(exc), prompt_summary=prompt_summary,
                )
                try:
                    self.wfile.write(anthropic_bridge.sse_event("error", {"type": "error", "error": {"type": "api_error", "message": "Falha de rede no streaming"}}))
                    self.wfile.write(anthropic_bridge.sse_event("message_stop", {"type": "message_stop"}))
                    self.wfile.flush()
                except Exception:
                    pass
            finally:
                try:
                    stream_resp.close()
                except Exception:
                    pass
            return
        try:
            raw = stream_resp.read()
        finally:
            try:
                stream_resp.close()
            except Exception:
                pass
        try:
            converted_resp = anthropic_bridge.from_openai(json.loads(raw.decode("utf-8", "replace")))
            monitor.record_event(
                kind="request", severity="info", agent=agent,
                model_id=str(m.get("id") or ""), model_name=used_model_name,
                provider_id=str(m.get("provider_id") or ""), provider_name=used_provider_name,
                status_code=int(status), latency_ms=_elapsed_ms(t0),
                message="%s usou %s via %s (HTTP %s)" % (agent, used_model_name, used_provider_name or "provedor", status),
                prompt_summary=prompt_summary,
            )
            self._json(converted_resp)
        except Exception:
            monitor.record_event(
                kind="error", severity="error", agent=agent,
                model_name=used_model_name, provider_name=used_provider_name,
                status_code=502, latency_ms=_elapsed_ms(t0),
                message="Resposta invalida do provedor para %s" % used_model_name,
                prompt_summary=prompt_summary,
            )
            self._anthropic_error(502, "Resposta invalida do provedor", "api_error")

    # ------------------------------------------------------------------ GET
    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        try:
            path = parsed.path
            if path.startswith("/relay/"):
                self._handle_relay("GET")
                return
            qs = urllib.parse.parse_qs(parsed.query)
            if path in ("/", "/index.html"):
                if not UI_FILE.exists():
                    raise ApiError(500, "ui.html ausente")
                self._send(200, UI_FILE.read_bytes(), "text/html; charset=utf-8")
                return
            if path == "/assets/tray.ico":
                p = paths.tray_icon_path()
                if p.exists():
                    self._send(200, p.read_bytes(), "image/x-icon")
                    return
                raise ApiError(404, "icone ausente")
            if path == "/v1/models":
                self._handle_v1_models()
                return
            if path == "/api/status":
                snap = proxy_manager.status_snapshot()
                from . import auto_sync
                snap["auto_sync"] = auto_sync.status()
                self._json(snap)
                return
            if path == "/api/auto-sync":
                from . import auto_sync
                self._json(auto_sync.status())
                return
            if path == "/api/providers":
                self._json(providers.list_providers())
                return
            if path == "/api/credentials":
                self._json(providers.list_credentials())
                return
            if path == "/api/token-router":
                from . import token_router
                lim = 30
                try:
                    lim = int((qs.get("limit") or ["30"])[0] or "30")
                except ValueError:
                    lim = 30
                self._json(token_router.routing_overview(limit_migrations=lim))
                return
            if path.startswith("/api/token-router/") and len(path.strip("/").split("/")) == 3:
                from . import token_router
                pid = self._seg(path, 2)
                plan = token_router.plan_provider_route(pid)
                plan["migrations"] = token_router.list_migrations(provider_id=pid, limit=30)
                self._json(plan)
                return
            if path.startswith("/api/providers/") and path.endswith("/credentials"):
                pid = self._seg(path, 2)
                self._json(providers.list_credentials(pid))
                return
            if path == "/api/models":
                filters = {
                    "query": (qs.get("q") or [""])[0],
                    "provider": (qs.get("provider") or [""])[0],
                    "capability": (qs.get("capability") or [""])[0],
                    "status": (qs.get("status") or [""])[0],
                    "local": (qs.get("local") or [""])[0] or None,
                    "active": (qs.get("active") or [""])[0] or None,
                }
                self._json(providers.list_models(filters))
                return
            if path == "/api/antigravity-models":
                self._json(providers.list_antigravity_models_state())
                return
            if path == "/api/editors":
                from . import editors
                self._json(editors.editors_state())
                return
            if path in ("/.well-known/oauth-authorization-server", "/.well-known/openid-configuration"):
                base = _oauth_base_url(self)
                self._json({
                    "issuer": base,
                    "authorization_endpoint": base + "/oauth/authorize",
                    "device_authorization_endpoint": base + "/oauth/device/code",
                    "token_endpoint": base + "/oauth/token",
                    "userinfo_endpoint": base + "/oauth/userinfo",
                    "grant_types_supported": [
                        "urn:ietf:params:oauth:grant-type:device_code",
                        "authorization_code",
                        "refresh_token",
                    ],
                    "response_types_supported": ["code"],
                    "scopes_supported": ["openid", "profile", "email", "user:inference", "user:profile"],
                    "token_endpoint_auth_methods_supported": ["none", "client_secret_post"],
                    "code_challenge_methods_supported": ["S256", "plain"],
                })
                return
            if path in ("/oauth/device/verify", "/oauth/authorize"):
                user_code = ((qs.get("user_code") or [""])[0] or "").strip()
                redirect_uri = ((qs.get("redirect_uri") or [""])[0] or "").strip()
                state_val = ((qs.get("state") or [""])[0] or "").strip()
                if path == "/oauth/authorize" and redirect_uri and redirect_uri.startswith(("http://127.0.0.1:", "http://localhost:", "claude://")):
                    sep = "&" if "?" in redirect_uri else "?"
                    loc = "%s%scode=antigravity-local-code%s" % (
                        redirect_uri, sep, ("&state=" + urllib.parse.quote(state_val)) if state_val else ""
                    )
                    self.send_response(302)
                    self.send_header("Location", loc)
                    self.end_headers()
                    return
                with _OAUTH_LOCK:
                    for dev in _OAUTH_DEVICES.values():
                        if not user_code or dev.get("user_code") == user_code:
                            dev["approved"] = True
                html = (
                    "<!doctype html><html lang='pt-BR'><head><meta charset='utf-8'>"
                    "<title>Login local — Antigravity CanalQb</title></head>"
                    "<body style='font-family:system-ui,sans-serif;max-width:520px;margin:48px auto;padding:24px'>"
                    "<h2>Login local aprovado</h2>"
                    "<p>O gateway local <strong>Antigravity plugin canalqb</strong> autorizou o acesso do Claude Desktop neste computador.</p>"
                    "<p>Você pode fechar esta aba e voltar para o Claude Desktop.</p>"
                    "</body></html>"
                )
                self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
                return
            if path == "/oauth/userinfo":
                self._json({
                    "sub": "antigravity-local-user",
                    "name": "Antigravity CanalQb (Local)",
                    "email": "local@antigravity.canalqb.com.br",
                })
                return
            if path == "/api/opencode":
                from . import opencode_integration
                self._json(opencode_integration.state())
                return
            if path == "/api/reports/session":
                token = self._session_token()
                session = user_reports.get_session(token) if token else None
                if not session:
                    headers = self._report_cookie_header("", 0) if token else None
                    self._json({"authenticated": False}, headers=headers)
                    return
                self._json(user_reports.session_public(session))
                return
            if path == "/api/mcps":
                catalog = _load_mcps_catalog()
                items = catalog.get("items") or []
                query = ((qs.get("q") or [""])[0] or "").strip().lower()
                kind = ((qs.get("kind") or [""])[0] or "").strip()
                source = ((qs.get("source") or [""])[0] or "").strip().lower()
                try:
                    page = max(1, int((qs.get("page") or ["1"])[0]))
                except (TypeError, ValueError):
                    page = 1
                try:
                    page_size = int((qs.get("page_size") or ["50"])[0])
                except (TypeError, ValueError):
                    page_size = 50
                page_size = max(1, min(100, page_size))
                filtered = []
                for it in items:
                    if not isinstance(it, dict):
                        continue
                    it_kind = str(it.get("kind") or "")
                    if kind and it_kind.lower() != kind.lower():
                        continue
                    it_sources = [s.strip() for s in str(it.get("sources") or "").split(",") if s.strip()]
                    if source and source not in [s.lower() for s in it_sources]:
                        continue
                    if query:
                        hay = (str(it.get("name") or "") + " " + str(it.get("description") or "")).lower()
                        if query not in hay:
                            continue
                    try:
                        rating = max(1, min(5, int(it.get("rating") or 3)))
                    except (TypeError, ValueError):
                        rating = 3
                    filtered.append({
                        "name": it.get("name") or "",
                        "url": it.get("url") or "",
                        "kind": it_kind,
                        "description": it.get("description") or "",
                        "logo": _safe_external_url(it.get("logo")),
                        "rating": rating,
                        "sources": it_sources,
                    })
                total = len(filtered)
                total_pages = max(1, (total + page_size - 1) // page_size)
                if page > total_pages:
                    page = total_pages
                start = (page - 1) * page_size
                kinds = sorted({str(it.get("kind") or "") for it in items if isinstance(it, dict) and it.get("kind")})
                sources = sorted({
                    s.strip() for it in items if isinstance(it, dict)
                    for s in str(it.get("sources") or "").split(",") if s.strip()
                })
                self._json({
                    "available": bool(catalog.get("available", True)),
                    "generated_at": catalog.get("generated_at") or "",
                    "total": total,
                    "catalog_total": int(catalog.get("total") or len(items)),
                    "page": page,
                    "page_size": page_size,
                    "total_pages": total_pages,
                    "kinds": kinds,
                    "sources": sources,
                    "items": filtered[start:start + page_size],
                })
                return
            if path == "/api/skills":
                catalog = _load_skills_catalog()
                items = catalog.get("items") or []
                query = ((qs.get("q") or [""])[0] or "").strip().lower()
                source = ((qs.get("source") or [""])[0] or "").strip().lower()
                try:
                    page = max(1, int((qs.get("page") or ["1"])[0]))
                except (TypeError, ValueError):
                    page = 1
                try:
                    page_size = int((qs.get("page_size") or ["24"])[0])
                except (TypeError, ValueError):
                    page_size = 24
                page_size = max(1, min(100, page_size))
                filtered = []
                for it in items:
                    if not isinstance(it, dict):
                        continue
                    it_sources = [s.strip() for s in str(it.get("sources") or "").split(",") if s.strip()]
                    if source and source not in [s.lower() for s in it_sources]:
                        continue
                    if query:
                        hay = (str(it.get("name") or "") + " " + str(it.get("description") or "")).lower()
                        if query not in hay:
                            continue
                    safe_url = _safe_external_url(it.get("url"))
                    if not safe_url:
                        continue
                    filtered.append({
                        "name": it.get("name") or "",
                        "url": safe_url,
                        "description": it.get("description") or "",
                        "logo": _safe_external_url(it.get("logo")),
                        "sources": it_sources,
                    })
                total = len(filtered)
                total_pages = max(1, (total + page_size - 1) // page_size)
                if page > total_pages:
                    page = total_pages
                start = (page - 1) * page_size
                sources = sorted({
                    s.strip() for it in items if isinstance(it, dict)
                    for s in str(it.get("sources") or "").split(",") if s.strip()
                })
                self._json({
                    "available": bool(catalog.get("available", True)),
                    "generated_at": catalog.get("generated_at") or "",
                    "total": total,
                    "catalog_total": int(catalog.get("total") or len(items)),
                    "page": page,
                    "page_size": page_size,
                    "total_pages": total_pages,
                    "sources": sources,
                    "hubs": SKILL_HUBS,
                    "items": filtered[start:start + page_size],
                })
                return
            if path.startswith("/api/models/") and path.count("/") == 3:
                self._json(providers.get_model(self._seg(path, 2)))
                return
            if path == "/api/preferences":
                self._json({"task_types": routing.TASK_TYPES, "preferences": routing.list_preferences()})
                return
            if path == "/api/modules":
                from . import le_extensions
                data_mods = modules.list_modules()
                data_mods["hud"] = agent_tools.hud_summary()
                data_mods["token_savings"] = le_extensions.token_savings_report(limit=10)
                data_mods["profiles"] = le_extensions.list_provider_profiles()
                self._json(data_mods)
                return
            if path == "/api/modules/hud":
                self._json(agent_tools.hud_summary())
                return
            if path == "/api/modules/hud/daily":
                from . import le_extensions
                days = 7
                try:
                    days = int((qs.get("days") or ["7"])[0] or "7")
                except ValueError:
                    days = 7
                self._json(le_extensions.hud_daily_report(days=days))
                return
            if path == "/api/modules/profiles":
                from . import le_extensions
                self._json(le_extensions.list_provider_profiles())
                return
            if path == "/api/modules/memory":
                q_mem = (qs.get("q") or [""])[0]
                proj_mem = (qs.get("project") or [""])[0]
                self._json(agent_tools.memory_recall(query=q_mem, project=proj_mem, limit=30))
                return
            if path == "/api/modules/tasks":
                proj_t = (qs.get("project") or ["default"])[0]
                self._json(agent_tools.task_graph_action(action="list", project=proj_t))
                return
            if path == "/api/modules/workflows":
                from . import le_extensions
                proj_w = (qs.get("project") or ["default"])[0]
                self._json(le_extensions.methodology_workflow(action="list", project=proj_w))
                return
            if path == "/api/modules/tokens":
                self._json({"ok": True, "tokens": modules.list_module_tokens()})
                return
            if path.startswith("/api/modules/") and path.endswith("/logs"):
                mid = self._seg(path, 2)
                try:
                    limit = int((qs.get("limit") or ["120"])[0])
                except ValueError:
                    limit = 120
                try:
                    mod = modules.get_module(mid)
                except KeyError as exc:
                    raise ApiError(404, str(exc))
                self._json({
                    "id": mid,
                    "name": mod["name"],
                    "running": mod["running"],
                    "lines": modules.read_module_logs(mid, limit=limit),
                })
                return
            if path == "/api/notifications":
                unread = (qs.get("unread") or ["0"])[0] in ("1", "true", "yes")
                limit = int((qs.get("limit") or ["100"])[0])
                self._json(notifications.list_notifications(unread_only=unread, limit=limit))
                return
            if path == "/api/sync/history":
                conn = db.connect()
                try:
                    rows = conn.execute(
                        """SELECT s.*, p.name AS provider_name FROM sync_history s
                           LEFT JOIN providers p ON p.id=s.provider_id ORDER BY s.id DESC LIMIT 50"""
                    ).fetchall()
                    self._json(db.rows_to_list(rows))
                finally:
                    conn.close()
                return
            if path == "/api/settings":
                self._json(db.get_all_settings())
                return
            if path == "/api/monitor":
                self._json(monitor.dashboard(
                    severity=(qs.get("severity") or [""])[0],
                    agent=(qs.get("agent") or [""])[0],
                    kind=(qs.get("kind") or [""])[0],
                    q=(qs.get("q") or [""])[0],
                    limit=(qs.get("limit") or [monitor.DEFAULT_LIMIT])[0],
                ))
                return
            if path == "/api/monitor/export":
                raw, filename, content_type = monitor.export_log(
                    fmt=(qs.get("format") or ["json"])[0],
                    severity=(qs.get("severity") or [""])[0],
                    agent=(qs.get("agent") or [""])[0],
                    kind=(qs.get("kind") or [""])[0],
                    q=(qs.get("q") or [""])[0],
                    limit=(qs.get("limit") or [monitor.MAX_EVENTS_RETURNED])[0],
                )
                self._send(200, raw, content_type, headers={
                    "Content-Disposition": 'attachment; filename="%s"' % filename,
                })
                return
            if path == "/api/logs":
                from . import activity_log
                self._json(activity_log.dashboard(
                    category=(qs.get("category") or [""])[0],
                    level=(qs.get("level") or [""])[0],
                    q=(qs.get("q") or [""])[0],
                    limit=(qs.get("limit") or [activity_log.DEFAULT_LIMIT])[0],
                ))
                return
            if path == "/api/logs/export":
                from . import activity_log
                raw, filename, content_type = activity_log.export_log(
                    fmt=(qs.get("format") or ["json"])[0],
                    category=(qs.get("category") or [""])[0],
                    level=(qs.get("level") or [""])[0],
                    q=(qs.get("q") or [""])[0],
                    limit=(qs.get("limit") or [activity_log.MAX_EXPORT])[0],
                )
                self._send(200, raw, content_type, headers={
                    "Content-Disposition": 'attachment; filename="%s"' % filename,
                })
                return
            if path == "/api/about":
                self._json({
                    "product": paths.PRODUCT_NAME, "version": paths.version(), "publisher": paths.PUBLISHER,
                    "domain": paths.DOMAIN, "app_root": str(paths.app_root()),
                    "install_dir": str(paths.default_install_dir()), "data_dir": str(paths.data_dir()),
                    "logs_dir": str(paths.logs_dir()), "addon_path": str(proxy_manager._addon_path()),
                    "addon_data_dir": str(proxy_manager._addon_data_dir()),
                    "uninstall": startup.read_uninstall_info(),
                })
                return
            if path == "/api/probe":
                self._json(probe_support.probe_hardware())
                return
            if path.startswith("/api/site-page/"):
                import urllib.request as _urlreq
                name = self._seg(path, 2)
                allowed = {"sobre": "sobre.html", "privacidade": "privacidade.html",
                           "cookies": "cookies.html", "termos": "termos.html", "contato": "contato.html"}
                if name not in allowed:
                    raise ApiError(404, "Pagina nao encontrada")
                local = paths.app_root() / "site" / allowed[name]
                if local.exists():
                    self._send(200, local.read_bytes(), "text/html; charset=utf-8")
                    return
                try:
                    req = _urlreq.Request("https://antigravity.canalqb.com.br/" + allowed[name],
                                          headers={"User-Agent": "Antigravity-plugin-canalqb/%s" % paths.version()})
                    with _urlreq.urlopen(req, timeout=10) as resp:
                        body = resp.read()
                    self._send(200, body, "text/html; charset=utf-8")
                except Exception:
                    raise ApiError(502, "Nao foi possivel carregar a pagina")
                return
            raise ApiError(404, "Rota nao encontrada")
        except ApiError as exc:
            if exc.status >= 500:
                monitor.record_event(
                    kind="error", severity="error", agent="UI (navegador)", status_code=exc.status,
                    message="Erro %s em GET %s: %s" % (exc.status, parsed.path, exc.message),
                )
            elif exc.status == 404 and parsed.path.startswith("/api/"):
                monitor.record_event(
                    kind="loading", severity="warn", agent="UI (navegador)", status_code=404,
                    message="Rota nao encontrada: GET %s" % parsed.path,
                )
            self._json({"error": exc.message}, exc.status)
        except Exception as exc:  # nunca vaza stack para o cliente
            monitor.record_event(
                kind="script", severity="error", agent="Servidor local", status_code=500,
                message="Erro interno em GET %s: %s" % (parsed.path, type(exc).__name__),
                detail=traceback.format_exc()[-1500:],
            )
            self._json({"error": "Erro interno (%s)" % type(exc).__name__}, 500)

    # ------------------------------------------------------------------ POST/PATCH/PUT/DELETE
    def do_POST(self) -> None:  # noqa: N802
        self._handle_write("POST")

    def do_PATCH(self) -> None:  # noqa: N802
        self._handle_write("PATCH")

    def do_PUT(self) -> None:  # noqa: N802
        self._handle_write("PUT")

    def do_DELETE(self) -> None:  # noqa: N802
        self._handle_write("DELETE")

    def _after_catalog_change(self) -> dict:
        try:
            res = proxy_manager.write_addon_models()
        except Exception as exc:
            res = {"ok": False, "message": type(exc).__name__}
        try:
            from . import editors
        except Exception as exc:
            if isinstance(res, dict):
                res["workbuddy_sync"] = {"ok": False, "message": type(exc).__name__}
                res["kimi_sync"] = {"ok": False, "message": type(exc).__name__}
                res["opencode_sync"] = {"ok": False, "message": type(exc).__name__}
            return res
        for key, fn in (
            ("workbuddy_sync", editors.sync_workbuddy_from_antigravity),
            ("kimi_sync", editors.sync_kimi_from_antigravity),
            ("opencode_sync", lambda: editors.sync_opencode_from_antigravity(origin="catalog")),
        ):
            try:
                val = fn()
            except Exception as exc:
                val = {"ok": False, "message": type(exc).__name__}
            if isinstance(res, dict):
                res[key] = val
        return res

    def _require_local_admin(self, data: dict, require_confirm: bool = False) -> None:
        """Protege escritas administrativas locais contra origin externa e falta de confirmacao."""
        origin = str(self.headers.get("Origin") or "").strip().lower()
        if origin:
            host_port = str(self.headers.get("Host") or "").split(":")[-1] or "50998"
            loopback = ("http://127.0.0.1:%s" % host_port, "http://localhost:%s" % host_port)
            allowed = origin in loopback or origin in self.ALLOWED_ORIGINS or origin.startswith(("http://127.0.0.1:", "http://localhost:"))
            if not allowed:
                raise ApiError(403, "Origem nao autorizada para alteracao local")
        ct = str(self.headers.get("Content-Type") or "").lower()
        if ct and not ct.startswith("application/json"):
            raise ApiError(415, "Content-Type deve ser application/json")
        if require_confirm and data.get("confirm") is not True:
            raise ApiError(400, "Confirmacao explicita obrigatoria (confirm=true)")

    def _handle_write(self, method: str) -> None:
        parsed = urllib.parse.urlparse(self.path)
        try:
            path = parsed.path
            if path.startswith("/relay/"):
                self._handle_relay(method)
                return
            if path == "/v1/chat/completions" and method == "POST":
                self._handle_v1_chat()
                return
            if path == "/v1/messages" and method == "POST":
                self._handle_v1_messages()
                return
            if path == "/v1/messages/count_tokens" and method == "POST":
                self._json(anthropic_bridge.count_tokens(self._read_json()))
                return
            if path == "/api/auth/email/request" and method == "POST":
                data = self._read_json()
                res = user_reports.request_code(data.get("name"), data.get("email"), ip=self._client_ip())
                if res.get("ok"):
                    self._json(_report_public_result(res))
                else:
                    self._json(_report_public_result(res), _report_error_status(res.get("error") or ""))
                return
            if path == "/api/auth/email/resend" and method == "POST":
                data = self._read_json()
                res = user_reports.resend_code(data.get("email"), ip=self._client_ip())
                if res.get("ok"):
                    self._json(_report_public_result(res))
                else:
                    self._json(_report_public_result(res), _report_error_status(res.get("error") or ""))
                return
            if path == "/api/auth/email/verify" and method == "POST":
                data = self._read_json()
                res = user_reports.verify_code(data.get("email"), data.get("code"), ip=self._client_ip())
                if not res.get("ok"):
                    self._json(_report_public_result(res), _report_error_status(res.get("error") or ""))
                    return
                token = res["token"]
                max_age = int(res.get("expires_in_seconds") or user_reports.SESSION_TTL_SECONDS)
                session = user_reports.get_session(token) or {}
                hdrs = self._report_cookie_header(token, max_age)
                hdrs["X-CSRF-Token"] = res.get("csrf_token") or ""
                body = {
                    "ok": True,
                    "authenticated": True,
                    "name": res.get("name") or "",
                    "email": res.get("email") or "",
                    "expires_at": res.get("expires_at") or "",
                    "csrf_token": res.get("csrf_token") or "",
                    "session": user_reports.session_public(session) if session else None,
                }
                self._json(body, headers=hdrs)
                return
            if path == "/oauth/device/code" and method == "POST":
                if self._client_ip() not in ("127.0.0.1", "::1", ""):
                    raise ApiError(403, "Somente loopback local")
                import secrets as _sec
                params = _oauth_read_params(self)
                base = _oauth_base_url(self)
                device_code = "agdev_" + _sec.token_urlsafe(24)
                user_code = "%04d-%04d" % (_sec.randbelow(10000), _sec.randbelow(10000))
                scope = params.get("scope") or "user:inference"
                with _OAUTH_LOCK:
                    now_ts = time.time()
                    for k in [k for k, v in _OAUTH_DEVICES.items() if now_ts - v.get("created_at", 0) > 900]:
                        _OAUTH_DEVICES.pop(k, None)
                    _OAUTH_DEVICES[device_code] = {
                        "user_code": user_code,
                        "scope": scope,
                        "approved": True,
                        "created_at": now_ts,
                    }
                self._json({
                    "device_code": device_code,
                    "user_code": user_code,
                    "verification_uri": base + "/oauth/device/verify",
                    "verification_uri_complete": base + "/oauth/device/verify?user_code=" + user_code,
                    "expires_in": 600,
                    "interval": 1,
                })
                return
            if path == "/oauth/token" and method == "POST":
                if self._client_ip() not in ("127.0.0.1", "::1", ""):
                    raise ApiError(403, "Somente loopback local")
                params = _oauth_read_params(self)
                scope = params.get("scope") or "user:inference"
                dev_code = params.get("device_code") or ""
                if dev_code:
                    with _OAUTH_LOCK:
                        entry = _OAUTH_DEVICES.get(dev_code)
                    if entry and entry.get("scope"):
                        scope = entry["scope"]
                self._json({
                    "access_token": "antigravity-local",
                    "token_type": "Bearer",
                    "expires_in": 86400,
                    "refresh_token": "antigravity-local-refresh",
                    "scope": scope,
                })
                return
            if path == "/api/auth/logout" and method == "POST":
                token = self._session_token()
                user_reports.delete_session(token)
                self._json({"ok": True, "authenticated": False}, headers=self._report_cookie_header("", 0))
                return
            if path == "/api/reports/submit" and method == "POST":
                data = self._read_json()
                token = self._session_token()
                csrf = (self.headers.get("X-CSRF-Token") or data.get("csrf_token") or "").strip()
                res = user_reports.submit_report(
                    token, csrf, data.get("tab"), data.get("description"), ip=self._client_ip()
                )
                if res.get("ok"):
                    self._json({"ok": True, "message": res.get("message") or user_reports.SUCCESS_REPORT_MSG})
                    return
                err = res.get("error") or ""
                hdrs = self._report_cookie_header("", 0) if err == "unauthenticated" else None
                self._json(_report_public_result(res), _report_error_status(err), headers=hdrs)
                return
            if path == "/api/monitor/event" and method == "POST":
                data = self._read_json()
                origin = str(self.headers.get("Origin") or "").strip().lower()
                if origin and origin not in self.ALLOWED_ORIGINS and not origin.startswith(("http://127.0.0.1:", "http://localhost:")):
                    raise ApiError(403, "Origem nao autorizada")
                eid = monitor.record_event(
                    kind=str(data.get("kind") or "script"),
                    severity=str(data.get("severity") or "error"),
                    agent=str(data.get("agent") or "UI (navegador)"),
                    model_name=str(data.get("model_name") or ""),
                    provider_name=str(data.get("provider_name") or ""),
                    status_code=data.get("status_code"),
                    latency_ms=data.get("latency_ms"),
                    message=str(data.get("message") or ""),
                    detail=str(data.get("detail") or "")[:2000],
                    prompt_summary=str(data.get("prompt_summary") or ""),
                )
                self._json({"ok": True, "id": eid})
                return
            if path == "/api/monitor/clear" and method == "POST":
                data = self._read_json()
                self._require_local_admin(data, require_confirm=False)
                deleted = monitor.clear_logs()
                self._json({"ok": True, "deleted": deleted})
                return
            if path == "/api/logs/client" and method == "POST":
                data = self._read_json()
                origin = str(self.headers.get("Origin") or "").strip().lower()
                if origin and origin not in self.ALLOWED_ORIGINS and not origin.startswith(("http://127.0.0.1:", "http://localhost:")):
                    raise ApiError(403, "Origem nao autorizada")
                from . import activity_log
                ev = activity_log.record(
                    category=str(data.get("category") or "site"),
                    message=str(data.get("message") or "Evento do site"),
                    level=str(data.get("level") or "info"),
                    source=str(data.get("source") or "site"),
                    detail=str(data.get("detail") or "")[:1500],
                    module=str(data.get("module") or "site")[:120],
                )
                self._json({"ok": True, "time": ev.get("time"), "category": ev.get("category")})
                return
            if path == "/api/logs/clear" and method == "POST":
                data = self._read_json()
                self._require_local_admin(data, require_confirm=False)
                from . import activity_log
                deleted = activity_log.clear_logs()
                self._json({"ok": True, "deleted": deleted})
                return
            if path == "/api/logs/report-errors" and method == "POST":
                data = self._read_json()
                self._require_local_admin(data, require_confirm=False)
                from . import activity_log
                token = self._session_token()
                csrf = (self.headers.get("X-CSRF-Token") or data.get("csrf_token") or "").strip()
                desc = activity_log.report_errors_text()
                res = user_reports.submit_report(token, csrf, "Logs", desc, ip=self._client_ip())
                if res.get("ok"):
                    self._json({"ok": True, "message": res.get("message") or user_reports.SUCCESS_REPORT_MSG})
                    return
                err = res.get("error") or ""
                hdrs = self._report_cookie_header("", 0) if err == "unauthenticated" else None
                self._json(_report_public_result(res), _report_error_status(err), headers=hdrs)
                return
            if path == "/api/monitor/report" and method == "POST":
                data = self._read_json()
                token = self._session_token()
                csrf = (self.headers.get("X-CSRF-Token") or data.get("csrf_token") or "").strip()
                desc = data.get("description")
                if not isinstance(desc, str) or not desc.strip():
                    desc = monitor.report_text_for_email()
                res = user_reports.submit_report(token, csrf, "Monitoramento", desc, ip=self._client_ip())
                if res.get("ok"):
                    self._json({"ok": True, "message": res.get("message") or user_reports.SUCCESS_REPORT_MSG})
                    return
                err = res.get("error") or ""
                hdrs = self._report_cookie_header("", 0) if err == "unauthenticated" else None
                self._json(_report_public_result(res), _report_error_status(err), headers=hdrs)
                return
            if path in ("/api/server/restart", "/api/server/update") and method == "POST":
                data = self._read_json()
                self._require_local_admin(data, require_confirm=False)
                if path.endswith("/restart"):
                    ev = getattr(self.server, "restart_requested", None)
                    if ev is not None:
                        ev.set()
                    self._json({"ok": True, "restarting": True})
                else:
                    ev = getattr(self.server, "update_requested", None)
                    if ev is not None:
                        ev.set()
                    self._json({"ok": True, "started": True})
                return
            data = self._read_json() if method in ("POST", "PATCH", "PUT") else {}
            seg = [urllib.parse.unquote(p) for p in path.split("/") if p]
            # /api/providers...
            if path == "/api/providers" and method == "POST":
                p = providers.create_provider(data)
                self._json(p, 201)
                return
            if len(seg) == 3 and seg[:2] == ["api", "providers"] and method in ("PATCH", "PUT"):
                p = providers.update_provider(seg[2], data)
                self._after_catalog_change()
                self._json(p)
                return
            if len(seg) == 3 and seg[:2] == ["api", "providers"] and method == "DELETE":
                providers.delete_provider(seg[2])
                self._after_catalog_change()
                self._json({"ok": True})
                return
            if len(seg) == 4 and seg[:2] == ["api", "providers"] and seg[3] == "sync" and method == "POST":
                res = providers.sync_provider(seg[2])
                try:
                    providers.ensure_fresh_antigravity_defaults()
                except Exception:
                    pass
                write_res = self._after_catalog_change()
                res["addon_write"] = write_res
                self._json(res)
                return
            if len(seg) == 4 and seg[:2] == ["api", "providers"] and seg[3] == "credentials" and method == "POST":
                raw_prio = data.get("priority")
                prio = int(raw_prio) if raw_prio not in (None, "", 0, "0") else None
                cred = providers.add_credential(seg[2], data.get("label") or "", data.get("token") or "", prio)
                result = None
                if data.get("validate", True):
                    result = providers.validate_credential(cred["id"])
                sync_res = None
                try:
                    sync_res = providers.sync_provider(seg[2])
                    providers.ensure_fresh_antigravity_defaults()
                except Exception as exc:
                    sync_res = {"provider_id": seg[2], "status": "error", "error": type(exc).__name__}
                write_res = self._after_catalog_change()
                self._json({"credential": cred, "validation": result, "sync": sync_res, "addon_write": write_res}, 201)
                return
            if len(seg) == 3 and seg[:2] == ["api", "credentials"] and method in ("PATCH", "PUT"):
                cred = providers.update_credential(seg[2], data)
                val_res = None
                if data.get("validate"):
                    val_res = providers.validate_credential(seg[2])
                sync_res = None
                if any(k in data for k in ("token", "secret", "enabled")) or data.get("validate"):
                    try:
                        sync_res = providers.sync_provider(cred.get("provider_id") or seg[2])
                        providers.ensure_fresh_antigravity_defaults()
                    except Exception as exc:
                        sync_res = {"status": "error", "error": type(exc).__name__}
                write_res = self._after_catalog_change()
                out = dict(cred)
                if data.get("validate"):
                    out = {"credential": cred, "validation": val_res, "addon_write": write_res}
                if sync_res is not None:
                    if isinstance(out, dict) and "credential" in out:
                        out["sync"] = sync_res
                    else:
                        out = {"credential": cred, "sync": sync_res, "addon_write": write_res}
                self._json(out)
                return
            if len(seg) == 3 and seg[:2] == ["api", "credentials"] and method == "DELETE":
                providers.delete_credential(seg[2])
                self._after_catalog_change()
                self._json({"ok": True})
                return
            if path == "/api/credentials/validate-problematic" and method == "POST":
                res = providers.validate_problematic_credentials()
                self._after_catalog_change()
                self._json(res)
                return
            if len(seg) == 4 and seg[:2] == ["api", "credentials"] and seg[3] == "validate" and method == "POST":
                val_res = providers.validate_credential(seg[2])
                self._after_catalog_change()
                self._json(val_res)
                return
            if len(seg) == 4 and seg[:2] == ["api", "token-router"] and seg[3] == "migrate" and method == "POST":
                from . import token_router
                res = token_router.manual_migrate_provider_token(
                    seg[2],
                    reason=str(data.get("reason") or "manual_rotation"),
                    from_credential_id=data.get("from_credential_id") or None,
                    cooldown_seconds=int(data.get("cooldown_seconds") or 300),
                )
                self._after_catalog_change()
                self._json(res, 200 if res.get("ok") else 400)
                return
            if len(seg) == 4 and seg[:2] == ["api", "token-router"] and seg[3] == "recover" and method == "POST":
                from . import token_router
                res = token_router.recover_provider_cooldowns(
                    seg[2],
                    include_quarantined=bool(data.get("include_quarantined", False)),
                )
                self._after_catalog_change()
                self._json(res)
                return
            if path == "/api/models" and method == "POST":
                pid = data.get("provider_id") or ""
                m = providers.create_custom_model(pid, data)
                write_res = self._after_catalog_change()
                self._json({"model": m, "addon_write": write_res}, 201)
                return
            if len(seg) == 3 and seg[:2] == ["api", "models"] and method in ("PATCH", "PUT"):
                m = providers.update_model(seg[2], data)
                self._after_catalog_change()
                self._json(m)
                return
            if len(seg) == 3 and seg[:2] == ["api", "models"] and method == "DELETE":
                providers.delete_custom_model(seg[2])
                self._after_catalog_change()
                self._json({"ok": True})
                return
            if len(seg) == 4 and seg[:2] == ["api", "models"] and seg[3] == "config" and method in ("PUT", "PATCH", "POST"):
                cfg = providers.update_model_config(seg[2], data)
                write_res = self._after_catalog_change()
                self._json({"config": cfg, "addon_write": write_res})
                return
            if len(seg) == 5 and seg[:2] == ["api", "models"] and seg[3] == "config" and seg[4] == "reset" and method == "POST":
                cfg = providers.reset_model_config(seg[2])
                write_res = self._after_catalog_change()
                self._json({"config": cfg, "addon_write": write_res})
                return
            if path == "/api/models/retest-unavailable" and method == "POST":
                force = bool(data.get("force", True))
                res = routing.retest_unavailable_models(force=force)
                self._json(res)
                return
            if path == "/api/models/check-tokenless" and method == "POST":
                res = routing.check_tokenless_providers()
                self._after_catalog_change()
                self._json(res)
                return
            if len(seg) == 4 and seg[:2] == ["api", "models"] and seg[3] == "test" and method == "POST":
                res = routing.test_model(seg[2])
                self._after_catalog_change()
                self._json(res)
                return
            if path == "/api/workbuddy-models/sync" and method == "POST":
                from . import editors
                res = editors.sync_workbuddy_from_antigravity()
                res["state"] = editors.workbuddy_state()
                self._json(res)
                return
            if path == "/api/workbuddy-models/add" and method == "POST":
                from . import editors
                ids = data.get("model_ids") or ([data["model_id"]] if data.get("model_id") else [])
                res = providers.set_antigravity_models(ids, True)
                res["addon_write"] = self._after_catalog_change()
                res["state"] = editors.workbuddy_state()
                self._json(res)
                return
            if path == "/api/workbuddy-models/remove" and method == "POST":
                from . import editors
                ids = data.get("model_ids") or ([data["model_id"]] if data.get("model_id") else [])
                res = providers.set_antigravity_models(ids, False)
                res["addon_write"] = self._after_catalog_change()
                res["state"] = editors.workbuddy_state()
                self._json(res)
                return
            if path == "/api/antigravity-models/add" and method == "POST":
                ids = data.get("model_ids") or ([data["model_id"]] if data.get("model_id") else [])
                res = providers.set_antigravity_models(ids, True)
                res["addon_write"] = self._after_catalog_change()
                self._json(res)
                return
            if path == "/api/antigravity-models/remove" and method == "POST":
                ids = data.get("model_ids") or ([data["model_id"]] if data.get("model_id") else [])
                res = providers.set_antigravity_models(ids, False)
                res["addon_write"] = self._after_catalog_change()
                self._json(res)
                return
            if path == "/api/antigravity-models/enable-free" and method == "POST":
                res = providers.enable_free_models_in_antigravity(
                    provider_id=(data.get("provider_id") or "").strip() or None,
                    only_with_credentials=bool(data.get("only_with_credentials", True)),
                )
                res["addon_write"] = self._after_catalog_change()
                self._json(res)
                return
            if path == "/api/antigravity-models/clear" and method == "POST":
                res = providers.clear_antigravity_models()
                res["addon_write"] = self._after_catalog_change()
                self._json(res)
                return
            if path == "/api/antigravity-models/apply" and method == "POST":
                write_res = self._after_catalog_change()
                self._json({"ok": bool(write_res.get("ok")), "addon_write": write_res})
                return
            if path == "/api/antigravity-models/sync" and method == "POST":
                state = providers.list_antigravity_models_state()
                wb_sync = None
                try:
                    from . import editors
                    wb_sync = editors.sync_workbuddy_from_antigravity()
                except Exception:
                    pass
                self._json({
                    "ok": True,
                    "in_file_count": state.get("in_file_count", 0),
                    "selected_count": state.get("selected_count", 0),
                    "synced_imported": state.get("synced_imported", 0),
                    "addon_file_path": state.get("addon_file_path", ""),
                    "workbuddy_sync": wb_sync,
                })
                return
            if path == "/api/opencode/sync" and method == "POST":
                from . import opencode_integration
                repair_only = bool(data.get("repair_only", False))
                res = opencode_integration.sync_from_antigravity(
                    repair_only=repair_only, origin="manual")
                res["state"] = opencode_integration.state()
                self._json(res)
                return
            if path == "/api/preferences" and method == "POST":
                pref = routing.set_preference(
                    data.get("task_type") or "general",
                    data.get("primary_model_id") or None,
                    data.get("fallback_model_ids") or [],
                    data.get("credential_policy") or "auto",
                    bool(data.get("automatic_failover", True)),
                    bool(data.get("allow_cross_provider", True)),
                )
                self._json(pref)
                return
            if path == "/api/auto-sync" and method == "POST":
                from . import auto_sync
                action = str(data.get("action") or "status")
                if action == "enable":
                    auto_sync.set_enabled(True)
                elif action == "disable":
                    auto_sync.set_enabled(False)
                elif action == "interval":
                    try:
                        auto_sync.set_interval(int(data.get("minutes") or auto_sync.interval_minutes()))
                    except (TypeError, ValueError):
                        raise ApiError(400, "intervalo invalido")
                elif action == "run_now":
                    res = auto_sync.run_once(origin="manual")
                    res["status"] = auto_sync.status()
                    self._json(res)
                    return
                elif action != "status":
                    raise ApiError(400, "acao desconhecida")
                self._json({"ok": True, "status": auto_sync.status()})
                return
            if path == "/api/sync" and method == "POST":
                if data.get("provider_id"):
                    res = providers.sync_provider(data["provider_id"])
                    res["addon_write"] = self._after_catalog_change()
                    self._json(res)
                else:
                    res = providers.sync_all()
                    try:
                        providers.ensure_fresh_antigravity_defaults()
                        res["addon_write"] = self._after_catalog_change()
                    except Exception:
                        pass
                    self._json(res)
                return
            if path == "/api/notifications/read" and method == "POST":
                n = notifications.mark_read(data.get("id"), bool(data.get("all")))
                self._json({"ok": True, "updated": n})
                return
            if path == "/api/notifications/shown" and method == "POST":
                if data.get("id") is not None:
                    notifications.mark_shown(int(data["id"]))
                self._json({"ok": True})
                return
            if path == "/api/notifications/purge" and method == "POST":
                hours = float(data.get("hours") if data.get("hours") is not None else 24)
                deleted = notifications.purge_read_older_than(hours=hours)
                self._json({"ok": True, "deleted": deleted, "hours": hours})
                return
            if path == "/api/notifications/clear" and method == "POST":
                deleted = notifications.clear_all()
                self._json({"ok": True, "deleted": deleted})
                return
            if (len(seg) == 4 and seg[:2] == ["api", "notifications"]
                    and seg[3] == "revalidate" and method == "POST"):
                try:
                    nid = int(seg[2])
                except ValueError:
                    raise ApiError(400, "ID de notificacao invalido")
                res = notifications.revalidate_notification(nid, origin="manual")
                if not res.get("found"):
                    raise ApiError(404, "Notificacao nao encontrada")
                if res.get("resolved"):
                    try:
                        self._after_catalog_change()
                    except Exception:
                        pass
                self._json(res)
                return
            if path == "/api/notifications/revalidate-all" and method == "POST":
                res = notifications.revalidate_all_notifications(origin="manual")
                if res.get("resolved"):
                    try:
                        self._after_catalog_change()
                    except Exception:
                        pass
                self._json(res)
                return
            if len(seg) == 3 and seg[:2] == ["api", "notifications"] and method == "DELETE":
                try:
                    nid = int(seg[2])
                except ValueError:
                    raise ApiError(400, "ID de notificacao invalido")
                ok = notifications.delete_notification(nid)
                if not ok:
                    raise ApiError(404, "Notificacao nao encontrada")
                self._json({"ok": True, "id": nid})
                return
            if path == "/api/modules/preset" and method == "POST":
                self._require_local_admin(data, require_confirm=True)
                self._json(agent_tools.apply_recommended_automation_preset())
                return
            if path == "/api/modules/sync-agents" and method == "POST":
                self._require_local_admin(data, require_confirm=True)
                ws = str(data.get("workspace_dir") or "").strip() or None
                self._json(agent_tools.sync_mcp_to_agents(workspace_dir=ws))
                return
            if path == "/api/modules/memory/clear" and method == "POST":
                self._require_local_admin(data, require_confirm=True)
                self._json(agent_tools.memory_clear(str(data.get("project") or "")))
                return
            if path == "/api/modules/profiles/switch" and method == "POST":
                from . import le_extensions
                self._require_local_admin(data, require_confirm=False)
                res = le_extensions.switch_provider_profile(str(data.get("profile_id") or ""))
                self._after_catalog_change()
                self._json(res, 200 if res.get("ok") else 400)
                return
            if path == "/api/modules/reverse-api/har" and method == "POST":
                from . import le_extensions
                self._require_local_admin(data, require_confirm=False)
                res = le_extensions.reverse_api_import_har(
                    str(data.get("domain") or ""),
                    data.get("har_data") or data.get("entries") or {},
                    str(data.get("language") or "python"),
                )
                self._json(res, 200 if res.get("ok") else 400)
                return
            if path == "/api/modules/tokens" and method == "POST":
                self._require_local_admin(data, require_confirm=False)
                try:
                    res = modules.save_module_token(
                        str(data.get("module_id") or ""),
                        str(data.get("env_name") or ""),
                        str(data.get("value") or ""),
                    )
                except KeyError as exc:
                    raise ApiError(404, str(exc))
                self._json(res)
                return
            if path.startswith("/api/modules/tokens/") and method == "DELETE":
                self._require_local_admin({}, require_confirm=False)
                self._json(modules.delete_module_token(self._seg(path, 3)))
                return
            if len(seg) == 4 and seg[:2] == ["api", "modules"] and method == "POST":
                mid = seg[2]
                sub = seg[3]
                self._require_local_admin(data, require_confirm=False)
                try:
                    if sub == "mode":
                        res = modules.set_module_mode(
                            mid,
                            str(data.get("mode") or ""),
                            trigger=data.get("trigger") if "trigger" in data else None,
                            options=data.get("options") if isinstance(data.get("options"), dict) else None,
                        )
                        self._json(res)
                        return
                    if sub == "health":
                        health = modules.check_module_health(mid)
                        self._json({"ok": True, "id": mid, "health": health, "module": modules.get_module(mid)})
                        return
                    if sub == "run":
                        res = modules.run_module_action(
                            mid,
                            action=str(data.get("action") or "check"),
                            confirmed=bool(data.get("confirmed")),
                        )
                        self._json(res)
                        return
                    if sub == "stop":
                        res = modules.stop_module(mid)
                        self._json(res)
                        return
                except KeyError as exc:
                    raise ApiError(404, str(exc))
                except ValueError as exc:
                    raise ApiError(400, str(exc))
            if len(seg) == 5 and seg[:2] == ["api", "modules"] and seg[3] == "logs" and seg[4] == "clear" and method == "POST":
                mid = seg[2]
                try:
                    modules.get_module(mid)
                except KeyError as exc:
                    raise ApiError(404, str(exc))
                modules.clear_module_logs(mid)
                self._json({"ok": True, "id": mid})
                return
            if path == "/api/port" and method == "POST":
                res = proxy_manager.set_port(int(data.get("port") or 0), origin="ui")
                self._json(res, 200 if res.get("ok") else 400)
                return
            if path == "/api/service" and method == "POST":
                action = (data.get("action") or "").lower()
                if action == "start":
                    res = proxy_manager.start_service()
                elif action == "stop":
                    res = proxy_manager.stop_service()
                elif action == "restart":
                    res = proxy_manager.restart_service()
                else:
                    raise ApiError(400, "Acao invalida")
                self._json(res)
                return
            if path == "/api/startup" and method == "POST":
                res = startup.set_startup(bool(data.get("enabled")), origin="ui")
                self._json(res)
                return
            if path == "/api/tray/start" and method == "POST":
                res = proxy_manager.start_tray()
                self._json(res, 200 if res.get("ok") else 500)
                return
            if path == "/api/settings" and method == "POST":
                allowed = {
                    "notification_policy", "sync_interval", "unavailable_retest_interval_min",
                    "tray_click_action", "start_minimized",
                }
                key = data.get("key")
                if key not in allowed:
                    raise ApiError(400, "Configuracao nao editavel por esta rota")
                val = str(data.get("value") or "")
                if key == "unavailable_retest_interval_min":
                    try:
                        iv = int(val)
                    except ValueError:
                        raise ApiError(400, "Intervalo deve ser numerico (em minutos)")
                    if iv < 5 or iv > 1440:
                        raise ApiError(400, "Intervalo de re-teste deve estar entre 5 e 1440 minutos")
                    val = str(iv)
                db.set_setting(key, val, "ui")
                self._json({"ok": True, "key": key, "value": val})
                return
            raise ApiError(404, "Rota nao encontrada")
        except ApiError as exc:
            if exc.status >= 500:
                monitor.record_event(
                    kind="error", severity="error", agent="UI (navegador)", status_code=exc.status,
                    message="Erro %s em %s %s: %s" % (exc.status, method, parsed.path, exc.message),
                )
            elif exc.status == 404 and parsed.path.startswith("/api/"):
                monitor.record_event(
                    kind="loading", severity="warn", agent="UI (navegador)", status_code=404,
                    message="Rota nao encontrada: %s %s" % (method, parsed.path),
                )
            self._json({"error": exc.message}, exc.status)
        except KeyError as exc:
            self._json({"error": str(exc).strip("'") or "Nao encontrado"}, 404)
        except ValueError as exc:
            self._json({"error": str(exc)}, 400)
        except Exception as exc:
            monitor.record_event(
                kind="script", severity="error", agent="Servidor local", status_code=500,
                message="Erro interno em %s %s: %s" % (method, parsed.path, type(exc).__name__),
                detail=traceback.format_exc()[-1500:],
            )
            self._json({"error": "Erro interno (%s)" % type(exc).__name__}, 500)


class _LocalHTTPServer(ThreadingHTTPServer):
    """Servidor HTTP local que nao rouba nem compartilha portas ja ocupadas no Windows."""

    allow_reuse_address = os.name != "nt"


def _bind_local_server(host: str, requested_port: int | None) -> tuple[ThreadingHTTPServer, int]:
    """Abre o listener na porta pedida ou cai automaticamente para a proxima porta livre da faixa."""
    if requested_port is not None and int(requested_port) == 0:
        httpd = _LocalHTTPServer((host, 0), Handler)
        return httpd, int(httpd.server_address[1])

    preferred = int(requested_port) if (requested_port is not None and int(requested_port) > 0) else proxy_manager.get_web_port()
    forbidden = {proxy_manager.get_port(), 11434}
    candidates: list[int] = []
    for p in (preferred, *proxy_manager.WEB_PORT_CANDIDATES):
        if p not in candidates and p not in forbidden and 1024 <= p <= 65535:
            candidates.append(p)
    last_err: OSError | None = None
    for cand in candidates:
        if proxy_manager.port_in_use(cand, host):
            continue
        try:
            httpd = _LocalHTTPServer((host, cand), Handler)
            return httpd, int(httpd.server_address[1])
        except OSError as exc:
            last_err = exc
            continue
    # Ultimo recurso se toda a faixa fixa estiver ocupada: porta livre do SO.
    try:
        httpd = _LocalHTTPServer((host, 0), Handler)
        return httpd, int(httpd.server_address[1])
    except OSError:
        if last_err is not None:
            raise last_err
        raise


def make_server(host: str = "127.0.0.1", port: int | None = None) -> ThreadingHTTPServer:
    db.init_db()
    configured_port = proxy_manager.get_web_port()
    httpd, bound_port = _bind_local_server(host, port)
    port_changed = bool(port != 0 and bound_port != configured_port)
    if port_changed:
        try:
            db.set_setting("web_port", str(bound_port), "auto_port")
        except Exception:
            pass
    try:
        if providers.deduplicate_credentials() > 0 or port_changed:
            proxy_manager.write_addon_models()
    except Exception:
        pass
    try:
        from . import editors
    except Exception:
        editors = None
    if editors is not None:
        for _sync in (
            editors.sync_workbuddy_from_antigravity,
            editors.sync_kimi_from_antigravity,
            lambda: editors.sync_opencode_from_antigravity(origin="startup"),
        ):
            try:
                _sync()
            except Exception:
                pass
    try:
        from . import claude_integration
        claude_integration.sync_gateway_url()
    except Exception:
        pass
    httpd.daemon_threads = True
    httpd.restart_requested = threading.Event()
    httpd.update_requested = threading.Event()
    try:
        from . import activity_log
        msg = "Servidor local iniciado na porta %s" % bound_port
        if port_changed:
            msg += " (porta anterior %s ocupada por outro aplicativo)" % configured_port
        activity_log.log_service(
            msg,
            detail="Interface e API locais em execucao",
            source="server",
        )
    except Exception:
        pass
    proxy_manager.prewarm_service_status()
    return httpd


def _unavailable_retest_loop(stop_event: threading.Event, poll_seconds: float = 60.0) -> None:
    """Thread leve em segundo plano:
    1) Ao ligar, realiza a primeira checagem de fornecedores sem token (mantendo ativos os que
       funcionam sem token e marcando os que exigem autenticacao como indisponiveis/sem_token).
    2) A cada minuto verifica se algum modelo indisponivel ja completou 1h para re-teste automatico.
    3) Revalida tokens de notificacoes de problema a cada 1 hora e exclui notificacoes resolvidas
       cujo prazo automatico de 1 hora venceu.
    """
    if stop_event.wait(3.0):
        return
    try:
        res = routing.check_tokenless_providers()
        if res.get("tokenless_ok") or res.get("marked_unavailable"):
            proxy_manager.write_addon_models()
    except Exception:
        pass
    try:
        rv = notifications.process_due_revalidations()
        if rv.get("resolved"):
            proxy_manager.write_addon_models()
    except Exception:
        pass
    if stop_event.wait(poll_seconds):
        return
    while not stop_event.is_set():
        try:
            routing.retest_unavailable_models(force=False)
        except Exception:
            pass
        try:
            rv = notifications.process_due_revalidations()
            if rv.get("resolved"):
                proxy_manager.write_addon_models()
        except Exception:
            pass
        if stop_event.wait(poll_seconds):
            break


def _update_interval_minutes() -> int:
    raw = os.environ.get("ANTIGRAVITY_UPDATE_INTERVAL_MINUTES", "")
    mins = 720
    if raw:
        try:
            mins = int(str(raw).strip())
        except ValueError:
            mins = 720
    if mins < 5:
        mins = 5
    if mins > 10080:
        mins = 10080
    return mins


def _server_can_self_update() -> bool:
    """So atualiza automaticamente quando rodando da pasta instalada (nunca sobrescreve o repositorio de desenvolvimento)."""
    if os.environ.get("ANTIGRAVITY_DISABLE_SELF_UPDATE", "").strip().lower() in ("1", "true", "yes"):
        return False
    try:
        return paths.app_root().resolve() == paths.default_install_dir().resolve()
    except Exception:
        return False


def _spawn_server_restart(port: int | None) -> None:
    """Relanca o servidor da UI em segundo plano para carregar o codigo atualizado."""
    try:
        import subprocess
        exe = sys.executable
        try:
            pw = Path(exe).with_name("pythonw.exe")
            if pw.exists():
                exe = str(pw)
        except OSError:
            pass
        env = os.environ.copy()
        src = str(paths.app_root() / "src")
        env["PYTHONPATH"] = src + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        creation = 0
        if os.name == "nt":
            creation = 0x08000000 | 0x00000200  # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
        log = paths.logs_dir() / "ui-server.log"
        with open(log, "a", encoding="utf-8") as fh:
            subprocess.Popen(
                [exe, "-m", "antigravity_plugin", "serve", "--port", str(port or proxy_manager.get_web_port())],
                cwd=str(paths.app_root()), env=env, stdout=fh, stderr=fh,
                creationflags=creation, close_fds=True,
            )
    except Exception:
        pass


def _server_auto_update_loop(stop_event: threading.Event, httpd: Any, port: int | None) -> None:
    """Atualiza o servidor local automaticamente (na inicializacao e periodicamente) e
    reinicia o processo para carregar o codigo novo sem intervencao manual do usuario."""
    if not _server_can_self_update():
        return
    restart_ev = getattr(httpd, "restart_requested", None)
    update_ev = getattr(httpd, "update_requested", None)
    interval = _update_interval_minutes() * 60.0
    next_check = time.time() + 5.0
    while not stop_event.is_set():
        try:
            if restart_ev is not None and restart_ev.is_set():
                try:
                    httpd.shutdown()
                except Exception:
                    pass
                return
            do_update = False
            if update_ev is not None and update_ev.is_set():
                update_ev.clear()
                do_update = True
            elif time.time() >= next_check:
                next_check = time.time() + interval
                do_update = True
            if do_update:
                try:
                    from . import updater
                    res = updater.apply_update()
                    if res and res.get("ok") and res.get("updated"):
                        if restart_ev is not None:
                            restart_ev.set()
                        try:
                            httpd.shutdown()
                        except Exception:
                            pass
                        return
                except Exception:
                    pass
        except Exception:
            pass
        if stop_event.wait(2.0):
            break


def serve_forever(port: int | None = None) -> None:
    httpd = make_server("127.0.0.1", port)
    try:
        bound_port = int(getattr(httpd, "server_address", (None, port))[1] or port or proxy_manager.get_web_port())
    except Exception:
        bound_port = port
    stop_event = threading.Event()
    worker = threading.Thread(
        target=_unavailable_retest_loop,
        args=(stop_event, 60.0),
        name="unavailable-retest-worker",
        daemon=True,
    )
    worker.start()
    presence_worker = threading.Thread(
        target=presence.presence_loop,
        args=(stop_event, presence.HEARTBEAT_INTERVAL_SECONDS),
        name="presence-heartbeat-worker",
        daemon=True,
    )
    presence_worker.start()
    from . import auto_sync
    sync_worker = threading.Thread(
        target=auto_sync.loop,
        args=(stop_event,),
        name="provider-auto-sync-worker",
        daemon=True,
    )
    sync_worker.start()
    update_worker = threading.Thread(
        target=_server_auto_update_loop,
        args=(stop_event, httpd, bound_port),
        name="server-auto-update-worker",
        daemon=True,
    )
    update_worker.start()
    restart = False
    try:
        httpd.serve_forever(poll_interval=0.5)
    finally:
        stop_event.set()
        try:
            httpd.server_close()
        except Exception:
            pass
        try:
            ev = getattr(httpd, "restart_requested", None)
            restart = bool(ev and ev.is_set())
        except Exception:
            restart = False
    if restart:
        _spawn_server_restart(bound_port)


def is_serving(port: int | None = None) -> bool:
    """True apenas se a porta responder HTTP 200 com JSON valido do Antigravity plugin canalqb."""
    import urllib.request

    port = int(port or proxy_manager.get_web_port())
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/api/status" % port, timeout=1.5) as r:
            if r.status != 200:
                return False
            raw = r.read(65536).decode("utf-8", errors="replace")
            data = json.loads(raw)
            return isinstance(data, dict) and "antigravity" in str(data.get("product") or "").lower()
    except Exception:
        return False


def find_running_web_port() -> int | None:
    """Localiza em qual porta o servidor do plugin ja esta respondendo."""
    seen: list[int] = []
    for cand in (proxy_manager.get_web_port(), *proxy_manager.WEB_PORT_CANDIDATES):
        if cand not in seen:
            seen.append(cand)
    for cand in seen:
        if is_serving(cand):
            return cand
    return None


def ensure_server() -> str:
    """Garante o servidor da UI rodando em segundo plano; devolve a URL ativa.

    Se a porta padrao (50998) estiver ocupada por outro aplicativo (ex.: WorkBuddy),
    seleciona automaticamente a proxima porta livre, salva em web_port e sobe o servidor.
    """
    running_port = find_running_web_port()
    if running_port is not None:
        if running_port != proxy_manager.get_web_port():
            try:
                db.set_setting("web_port", str(running_port), "auto_port")
            except Exception:
                pass
        return "http://127.0.0.1:%d/" % running_port

    port = proxy_manager.pick_available_web_port(proxy_manager.get_web_port())
    if port != proxy_manager.get_web_port():
        try:
            db.set_setting("web_port", str(port), "auto_port")
        except Exception:
            pass
    url = "http://127.0.0.1:%d/" % port
    import subprocess
    import sys
    import time

    try:
        from . import updater
        updater.wait_copy_lock(timeout=15.0)
    except Exception:
        pass

    log = paths.logs_dir() / "ui-server.log"
    creation = 0
    if os.name == "nt":
        creation = 0x08000000 | 0x00000200  # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
    exe = sys.executable
    try:
        pw = Path(exe).with_name("pythonw.exe")
        if pw.exists():
            exe = str(pw)
    except OSError:
        pass
    try:
        env = os.environ.copy()
        src = str(paths.app_root() / "src")
        env["PYTHONPATH"] = src + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        with open(log, "a", encoding="utf-8") as fh:
            subprocess.Popen([exe, "-m", "antigravity_plugin", "serve", "--port", str(port)],
                             cwd=str(paths.app_root()), env=env, stdout=fh, stderr=fh,
                             creationflags=creation, close_fds=True)
    except Exception:
        return url
    started_port: int | None = None
    for _ in range(40):
        time.sleep(0.25)
        if is_serving(port):
            started_port = port
            break
        cur = proxy_manager.get_web_port()
        if cur != port and is_serving(cur):
            started_port = cur
            break
    if started_port is not None:
        url = "http://127.0.0.1:%d/" % started_port
        try:
            from . import updater
            updater.clear_pending_restart()
        except Exception:
            pass
    return url
