"""Servidor HTTP local da interface (Provedores e Modelos) em 127.0.0.1."""
from __future__ import annotations

import json
import mimetypes
import os
import threading
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from . import anthropic_bridge, db, notifications, paths, presence, probe_support, providers, proxy_manager, routing, startup

UI_FILE = Path(__file__).resolve().parent / "ui.html"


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
                "Access-Control-Allow-Headers": "Content-Type",
                "Access-Control-Allow-Private-Network": "true",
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

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in self._cors_headers().items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, data: Any, status: int = 200) -> None:
        raw = json.dumps(data, ensure_ascii=False, default=str).encode("utf-8")
        self._send(status, raw, "application/json; charset=utf-8")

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

    # ------------------------------------------------------------------ RELAY (multi-token failover)
    def _relay_reply(self, provider_id: str, subpath: str, method: str,
                     raw_body: bytes | None, timeout: float = 180.0,
                     extra_headers: dict[str, str] | None = None) -> None:
        incoming = {k: v for k, v in self.headers.items()}
        if extra_headers:
            incoming.update(extra_headers)
        status, resp_hdrs, stream_resp, err_body = routing.relay_upstream_open(
            provider_id, subpath, method, raw_body, incoming, timeout=timeout
        )
        skip_resp = {"transfer-encoding", "connection", "keep-alive", "content-encoding"}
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
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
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
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length > 20 * 1024 * 1024:
            self._json({"error": {"message": "Corpo muito grande", "type": "invalid_request_error"}}, 413)
            return
        raw_body = self.rfile.read(length) if length > 0 else b""
        try:
            body = json.loads(raw_body.decode("utf-8"))
        except Exception:
            self._json({"error": {"message": "JSON invalido", "type": "invalid_request_error"}}, 400)
            return
        ref = body.get("model") if isinstance(body, dict) else None
        if not isinstance(ref, str) or not ref.strip():
            self._json({"error": {"message": "Campo model obrigatorio", "type": "invalid_request_error"}}, 400)
            return
        m = providers.resolve_gateway_model(ref)
        if not m:
            self._json({"error": {"message": "Modelo nao encontrado ou indisponivel: %s" % ref,
                                  "type": "invalid_request_error", "code": "model_not_found"}}, 404)
            return
        self._relay_reply(m["provider_id"], "chat/completions", "POST", raw_body, timeout=600.0,
                          extra_headers={"X-CQb-Model-Id": m["id"]})

    def _anthropic_error(self, status: int, message: str, err_type: str = "invalid_request_error") -> None:
        self._json({"type": "error", "error": {"type": err_type, "message": message}}, status)

    def _handle_v1_messages(self) -> None:
        """Endpoint Anthropic Messages: o Claude usa o mesmo catalogo e roteamento do gateway."""
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length > 20 * 1024 * 1024:
            self._anthropic_error(413, "Corpo muito grande")
            return
        raw_body = self.rfile.read(length) if length > 0 else b""
        try:
            body = json.loads(raw_body.decode("utf-8"))
        except Exception:
            self._anthropic_error(400, "JSON invalido")
            return
        ref = body.get("model") if isinstance(body, dict) else None
        if not isinstance(ref, str) or not ref.strip():
            self._anthropic_error(400, "Campo model obrigatorio")
            return
        m = providers.resolve_gateway_model(ref)
        if not m:
            self._anthropic_error(404, "Modelo nao encontrado ou indisponivel: %s" % ref)
            return
        openai_body = anthropic_bridge.to_openai(body, m.get("external_model_id") or ref)
        converted = json.dumps(openai_body, ensure_ascii=False).encode("utf-8")
        incoming = {k: v for k, v in self.headers.items()}
        incoming["X-CQb-Model-Id"] = m["id"]
        incoming.pop("Content-Length", None)
        status, resp_hdrs, stream_resp, err_body = routing.relay_upstream_open(
            m["provider_id"], "chat/completions", "POST", converted, incoming, timeout=600.0
        )
        ctype = ""
        for k, v in resp_hdrs.items():
            if k.lower() == "content-type":
                ctype = str(v).lower()
                break
        if status >= 300 or stream_resp is None:
            raw_err = err_body if err_body is not None else (stream_resp.read() if stream_resp else b"")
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
            except (BrokenPipeError, ConnectionResetError, OSError):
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
            self._json(converted_resp)
        except Exception:
            self._anthropic_error(502, "Resposta invalida do provedor", "api_error")

    # ------------------------------------------------------------------ GET
    def do_GET(self) -> None:  # noqa: N802
        try:
            parsed = urllib.parse.urlparse(self.path)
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
                self._json(proxy_manager.status_snapshot())
                return
            if path == "/api/providers":
                self._json(providers.list_providers())
                return
            if path == "/api/credentials":
                self._json(providers.list_credentials())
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
            if path.startswith("/api/models/") and path.count("/") == 3:
                self._json(providers.get_model(self._seg(path, 2)))
                return
            if path == "/api/preferences":
                self._json({"task_types": routing.TASK_TYPES, "preferences": routing.list_preferences()})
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
            self._json({"error": exc.message}, exc.status)
        except Exception as exc:  # nunca vaza stack para o cliente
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
            wb = editors.sync_workbuddy_from_antigravity()
            km = editors.sync_kimi_from_antigravity()
            if isinstance(res, dict):
                res["workbuddy_sync"] = wb
                res["kimi_sync"] = km
        except Exception as exc:
            if isinstance(res, dict):
                res["workbuddy_sync"] = {"ok": False, "message": type(exc).__name__}
                res["kimi_sync"] = {"ok": False, "message": type(exc).__name__}
        return res

    def _handle_write(self, method: str) -> None:
        try:
            parsed = urllib.parse.urlparse(self.path)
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
            self._json({"error": exc.message}, exc.status)
        except KeyError as exc:
            self._json({"error": str(exc).strip("'") or "Nao encontrado"}, 404)
        except ValueError as exc:
            self._json({"error": str(exc)}, 400)
        except Exception as exc:
            self._json({"error": "Erro interno (%s)" % type(exc).__name__}, 500)


def make_server(host: str = "127.0.0.1", port: int | None = None) -> ThreadingHTTPServer:
    db.init_db()
    try:
        if providers.deduplicate_credentials() > 0:
            proxy_manager.write_addon_models()
    except Exception:
        pass
    try:
        from . import editors
        editors.sync_workbuddy_from_antigravity()
        editors.sync_kimi_from_antigravity()
    except Exception:
        pass
    port = int(port or proxy_manager.get_web_port())
    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.daemon_threads = True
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


def serve_forever(port: int | None = None) -> None:
    httpd = make_server("127.0.0.1", port)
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
    try:
        httpd.serve_forever()
    finally:
        stop_event.set()
        httpd.server_close()


def is_serving(port: int | None = None) -> bool:
    import urllib.request

    port = int(port or proxy_manager.get_web_port())
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/api/status" % port, timeout=1.5) as r:
            return r.status == 200
    except Exception:
        return False


def ensure_server() -> str:
    """Garante o servidor da UI rodando em segundo plano; devolve a URL."""
    port = proxy_manager.get_web_port()
    url = "http://127.0.0.1:%d/" % port
    if is_serving(port):
        return url
    import subprocess
    import sys
    import time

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
    for _ in range(40):
        time.sleep(0.25)
        if is_serving(port):
            break
    return url
