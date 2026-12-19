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

from . import db, notifications, paths, probe_support, providers, proxy_manager, routing, startup

UI_FILE = Path(__file__).resolve().parent / "ui.html"


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


class Handler(BaseHTTPRequestHandler):
    server_version = "AntigravityPluginCanalqb/1.0"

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

    # ------------------------------------------------------------------ GET
    def do_GET(self) -> None:  # noqa: N802
        try:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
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
            if path == "/api/status":
                self._json(proxy_manager.status_snapshot())
                return
            if path == "/api/providers":
                self._json(providers.list_providers())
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
            if path == "/api/google/dashboard":
                from . import google_manager
                self._json(google_manager.dashboard())
                return
            if path == "/api/google/services":
                from . import google_manager
                self._json(google_manager.list_services())
                return
            if path == "/api/google/logs":
                from . import google_manager
                service = (qs.get("service") or [""])[0] or None
                self._json(google_manager.list_logs(service))
                return
            if path == "/api/google/export":
                from . import google_manager
                self._json(google_manager.export_public())
                return
            if path == "/api/google/export.js":
                from . import google_manager
                js = google_manager.build_public_js().encode("utf-8")
                self._send(200, js, "application/javascript; charset=utf-8")
                return
            if path.startswith("/api/google/service/"):
                from . import google_manager
                self._json(google_manager.get_service(self._seg(path, 3)))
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
            return proxy_manager.write_addon_models()
        except Exception as exc:
            return {"ok": False, "message": type(exc).__name__}

    def _handle_write(self, method: str) -> None:
        try:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            data = self._read_json() if method in ("POST", "PATCH", "PUT") else {}
            seg = [urllib.parse.unquote(p) for p in path.split("/") if p]
            # /api/providers...
            if path == "/api/providers" and method == "POST":
                p = providers.create_provider(data)
                self._json(p, 201)
                return
            if len(seg) == 3 and seg[:2] == ["api", "providers"] and method in ("PATCH", "PUT"):
                self._json(providers.update_provider(seg[2], data))
                return
            if len(seg) == 3 and seg[:2] == ["api", "providers"] and method == "DELETE":
                providers.delete_provider(seg[2])
                self._json({"ok": True})
                return
            if len(seg) == 4 and seg[:2] == ["api", "providers"] and seg[3] == "sync" and method == "POST":
                res = providers.sync_provider(seg[2])
                write_res = self._after_catalog_change()
                res["addon_write"] = write_res
                self._json(res)
                return
            if len(seg) == 4 and seg[:2] == ["api", "providers"] and seg[3] == "credentials" and method == "POST":
                cred = providers.add_credential(seg[2], data.get("label") or "", data.get("token") or "",
                                                int(data.get("priority") or 10))
                result = None
                if data.get("validate", True):
                    result = providers.validate_credential(cred["id"])
                write_res = self._after_catalog_change()
                self._json({"credential": cred, "validation": result, "addon_write": write_res}, 201)
                return
            if len(seg) == 3 and seg[:2] == ["api", "credentials"] and method in ("PATCH", "PUT"):
                self._json(providers.update_credential(seg[2], data))
                return
            if len(seg) == 3 and seg[:2] == ["api", "credentials"] and method == "DELETE":
                providers.delete_credential(seg[2])
                self._json({"ok": True})
                return
            if len(seg) == 4 and seg[:2] == ["api", "credentials"] and seg[3] == "validate" and method == "POST":
                self._json(providers.validate_credential(seg[2]))
                return
            if path == "/api/models" and method == "POST":
                pid = data.get("provider_id") or ""
                m = providers.create_custom_model(pid, data)
                write_res = self._after_catalog_change()
                self._json({"model": m, "addon_write": write_res}, 201)
                return
            if len(seg) == 3 and seg[:2] == ["api", "models"] and method in ("PATCH", "PUT"):
                self._json(providers.update_model(seg[2], data))
                return
            if len(seg) == 3 and seg[:2] == ["api", "models"] and method == "DELETE":
                providers.delete_custom_model(seg[2])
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
            if len(seg) == 4 and seg[:2] == ["api", "models"] and seg[3] == "test" and method == "POST":
                self._json(routing.test_model(seg[2]))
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
            # ---- Google Integration Manager ----
            if path == "/api/google/import" and method == "POST":
                from . import google_manager
                self._json(google_manager.import_config(data))
                return
            if len(seg) >= 5 and seg[:4] == ["api", "google", "service", seg[3]] and len(seg) == 5:
                from . import google_manager
                name = seg[3]
                action = seg[4]
                if action in ("validate",) and method == "POST":
                    self._json(google_manager.validate_service(name))
                    return
                if action == "toggle" and method == "POST":
                    self._json(google_manager.set_enabled(name, bool(data.get("enabled"))))
                    return
                if action == "revoke" and method == "POST":
                    self._json(google_manager.revoke_credentials(name))
                    return
            if len(seg) == 4 and seg[:3] == ["api", "google", "service"] and method in ("PUT", "PATCH", "POST"):
                from . import google_manager
                self._json(google_manager.save_service(seg[3], data, origin="ui"))
                return
            if path == "/api/settings" and method == "POST":
                allowed = {"notification_policy", "sync_interval", "tray_click_action", "start_minimized"}
                key = data.get("key")
                if key not in allowed:
                    raise ApiError(400, "Configuracao nao editavel por esta rota")
                db.set_setting(key, str(data.get("value") or ""), "ui")
                self._json({"ok": True, "key": key, "value": data.get("value")})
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
    port = int(port or proxy_manager.get_web_port())
    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.daemon_threads = True
    return httpd


def serve_forever(port: int | None = None) -> None:
    httpd = make_server("127.0.0.1", port)
    try:
        httpd.serve_forever()
    finally:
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
