"""Gera um novo refresh token OAuth (Google) para os servicos usados pelo projeto.

Fluxo loopback (Desktop OAuth client): abre o navegador, aguarda o consentimento do
usuario e salva o resultado APENAS no cofre local:
  %USERPROFILE%\\.config\\opencode\\secrets\\google_services.json
Nunca imprime tokens/segredos. Uso:
  python scripts/google_refresh_token.py [--no-open] [--ports 8099] [--timeout 600]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import sys
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
IMPLEMENTACAO = ROOT / "implementacao.txt"
SECRETS_DIR = Path(os.environ.get("USERPROFILE", str(Path.home()))) / ".config" / "opencode" / "secrets"
OUT_FILE = SECRETS_DIR / "google_services.json"
AUTH_URL_FILE = Path(os.environ.get("TEMP", str(Path.home()))) / "opencode" / "google_auth_url.txt"

SCOPES = [
    "openid",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/userinfo.profile",
    "https://www.googleapis.com/auth/adsense",
    "https://www.googleapis.com/auth/webmasters",
    "https://www.googleapis.com/auth/siteverification",
    "https://www.googleapis.com/auth/analytics.readonly",
    "https://www.googleapis.com/auth/analytics.edit",
    "https://www.googleapis.com/auth/tagmanager.readonly",
    "https://www.googleapis.com/auth/tagmanager.edit.containers",
    "https://www.googleapis.com/auth/tagmanager.edit.containerversions",
    "https://www.googleapis.com/auth/tagmanager.publish",
    "https://www.googleapis.com/auth/blogger",
    "https://www.googleapis.com/auth/cloud-platform",
]


def load_installed_client() -> tuple[str, str]:
    """Le o client OAuth Desktop (installed) das credenciais locais em implementacao.txt."""
    txt = IMPLEMENTACAO.read_text(encoding="utf-8", errors="replace")
    for line in txt.splitlines():
        if "OAUTH" in line and '"installed"' in line:
            m = re.search(r'\{"installed":.*\}', line)
            if m:
                j = json.loads(m.group(0))["installed"]
                if j.get("client_id") and j.get("client_secret"):
                    return j["client_id"], j["client_secret"]
    env_id = os.environ.get("GOOGLE_OAUTH_CLIENT_ID", "")
    env_sec = os.environ.get("GOOGLE_OAUTH_CLIENT_SECRET", "")
    if env_id and env_sec:
        return env_id, env_sec
    raise SystemExit("Credenciais do client OAuth Desktop nao encontradas em implementacao.txt")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-open", action="store_true")
    ap.add_argument("--ports", default="8099,8100,8101,8102")
    ap.add_argument("--timeout", type=int, default=600)
    args = ap.parse_args()
    client_id, client_secret = load_installed_client()
    state = secrets.token_urlsafe(24)
    result: dict = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *a):
            return

        def do_GET(self):
            from urllib.parse import urlparse, parse_qs
            q = parse_qs(urlparse(self.path).query)
            if "error" in q:
                result["error"] = q["error"][0]
                self._reply("Autorizacao negada. Voce pode fechar esta janela.")
                return
            if "code" in q and q.get("state", [""])[0] == state:
                result["code"] = q["code"][0]
                self._reply("Autorizacao concluida! Voce ja pode fechar esta janela e voltar ao terminal.")
                return
            self._reply("Aguardando autorizacao do Google...")

        def _reply(self, msg: str):
            body = ("<!DOCTYPE html><html lang='pt-BR'><head><meta charset='utf-8'><title>Google OAuth</title></head>"
                    "<body style='font-family:Segoe UI,Arial;padding:30px;color:#333'><h2 style='color:#1f8a37'>Antigravity plugin canalqb</h2>"
                    "<p>%s</p></body></html>" % msg).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            if "code" in result or "error" in result:
                threading.Thread(target=self.server.shutdown, daemon=True).start()

    httpd = None
    port_used = 0
    for p in [int(x) for x in args.ports.split(",") if x.strip()]:
        try:
            httpd = HTTPServer(("127.0.0.1", p), Handler)
            port_used = p
            break
        except OSError:
            continue
    if httpd is None:
        print("Nenhuma porta de loopback livre em", args.ports)
        return 2
    redirect_uri = "http://127.0.0.1:%d" % port_used
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": " ".join(SCOPES),
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
        "state": state,
    }
    auth_url = "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode(params)
    try:
        AUTH_URL_FILE.parent.mkdir(parents=True, exist_ok=True)
        AUTH_URL_FILE.write_text(auth_url + "\n", encoding="utf-8")
    except OSError:
        pass
    print("Aguardando autorizacao no navegador (porta %d)..." % port_used, flush=True)
    print("URL de autorizacao salva em:", AUTH_URL_FILE, flush=True)
    if not args.no_open:
        try:
            webbrowser.open(auth_url)
        except Exception:
            pass
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    deadline = time.time() + args.timeout
    while time.time() < deadline and "code" not in result and "error" not in result:
        time.sleep(0.3)
    httpd.shutdown()
    httpd.server_close()
    if "error" in result:
        print("Autorizacao negada/erro:", result["error"])
        return 1
    if "code" not in result:
        print("Tempo esgotado sem autorizacao. Rode novamente.")
        return 1
    data = urllib.parse.urlencode({
        "code": result["code"], "client_id": client_id, "client_secret": client_secret,
        "redirect_uri": redirect_uri, "grant_type": "authorization_code",
    }).encode()
    req = urllib.request.Request("https://oauth2.googleapis.com/token", data=data, method="POST",
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            tok = json.loads(r.read())
    except Exception as exc:
        print("Falha ao trocar o codigo por token:", type(exc).__name__)
        return 1
    if not tok.get("refresh_token"):
        print("Resposta sem refresh_token (tente novamente com prompt=consent).")
        return 1
    SECRETS_DIR.mkdir(parents=True, exist_ok=True)
    out = {
        "refresh_token": tok["refresh_token"],
        "access_token": tok.get("access_token", ""),
        "token_type": tok.get("token_type", "Bearer"),
        "scope": tok.get("scope", " ".join(SCOPES)),
        "expires_at": time.time() + float(tok.get("expires_in", 3600)),
        "client_id": client_id,
        "client_secret": client_secret,
        "redirect_uri": redirect_uri,
        "atualizado_em": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    OUT_FILE.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        os.chmod(OUT_FILE, 0o600)
    except OSError:
        pass
    print("Refresh token salvo com sucesso em", OUT_FILE)
    print("Escopos concedidos:", out["scope"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
