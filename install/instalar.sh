#!/usr/bin/env bash
# Antigravity plugin canalqb — Instalador Linux / macOS / Termux (Modo Gateway)
# Instala o gateway unificado OpenAI (/v1) + Anthropic (/v1/messages) + MCP bridge,
# configura autoinicio via systemd --user (quando disponivel) e sincroniza agentes locais.
#
# Uso:
#   bash install/instalar.sh
#   bash install/instalar.sh --port 50998 --no-systemd
#   bash install/instalar.sh --uninstall

set -euo pipefail

PORT=50998
NO_SYSTEMD=0
UNINSTALL=0
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
XDG_DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
XDG_CONFIG_HOME="${XDG_CONFIG_HOME:-$HOME/.config}"
INSTALL_DIR="$XDG_DATA_HOME/antigravity-plugin-canalqb-app"
DATA_DIR="${ANTIGRAVITY_PLUGIN_DATA_DIR:-$XDG_DATA_HOME/antigravity-plugin-canalqb}"
BIN_DIR="$HOME/.local/bin"
WRAPPER="$BIN_DIR/antigravity-plugin"
UNIT_FILE="$XDG_CONFIG_HOME/systemd/user/antigravity-plugin.service"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --port) PORT="${2:-50998}"; shift 2 ;;
    --data-dir) DATA_DIR="${2:-$DATA_DIR}"; shift 2 ;;
    --no-systemd) NO_SYSTEMD=1; shift ;;
    --uninstall) UNINSTALL=1; shift ;;
    -h|--help)
      echo "Uso: $0 [--port 50998] [--data-dir DIR] [--no-systemd] [--uninstall]"
      exit 0
      ;;
    *) echo "[!] Opcao desconhecida: $1" >&2; exit 2 ;;
  esac
done

if [[ "$UNINSTALL" -eq 1 ]]; then
  echo "[>>] Removendo Antigravity plugin canalqb (modo gateway)..."
  if command -v systemctl >/dev/null 2>&1; then
    systemctl --user disable --now antigravity-plugin.service >/dev/null 2>&1 || true
  fi
  rm -f "$UNIT_FILE" "$WRAPPER"
  rm -rf "$INSTALL_DIR"
  echo "[OK] Instalacao removida. Dados do usuario preservados em: $DATA_DIR"
  exit 0
fi

PYTHON_BIN="${PYTHON_BIN:-$(command -v python3 || command -v python || true)}"
if [[ -z "$PYTHON_BIN" ]]; then
  echo "[ERRO] Python 3.10+ nao encontrado no PATH." >&2
  exit 1
fi

"$PYTHON_BIN" -c 'import sys; assert sys.version_info >= (3, 10), sys.version' || {
  echo "[ERRO] Python 3.10 ou superior e obrigatorio." >&2
  exit 1
}

VERSION="$(cat "$REPO_ROOT/VERSION" 2>/dev/null || echo '1.2.1')"
echo "=================================================================="
echo "  Antigravity plugin canalqb v$VERSION (Linux/macOS · Modo Gateway)"
echo "=================================================================="
echo "  Instalacao : $INSTALL_DIR"
echo "  Dados      : $DATA_DIR"
echo "  Gateway    : http://127.0.0.1:$PORT/v1"
echo "=================================================================="

mkdir -p "$INSTALL_DIR" "$DATA_DIR" "$BIN_DIR"
rm -rf "$INSTALL_DIR/src"
cp -R "$REPO_ROOT/src" "$INSTALL_DIR/src"
cp "$REPO_ROOT/VERSION" "$INSTALL_DIR/VERSION"
[[ -f "$REPO_ROOT/LEIA-ME.txt" ]] && cp "$REPO_ROOT/LEIA-ME.txt" "$INSTALL_DIR/LEIA-ME.txt"

cat > "$WRAPPER" <<EOF
#!/usr/bin/env bash
export ANTIGRAVITY_PLUGIN_DATA_DIR="\${ANTIGRAVITY_PLUGIN_DATA_DIR:-$DATA_DIR}"
export PYTHONPATH="$INSTALL_DIR/src\${PYTHONPATH:+:\$PYTHONPATH}"
exec "$PYTHON_BIN" -m antigravity_plugin "\$@"
EOF
chmod +x "$WRAPPER"
echo "[OK] Comando instalado em: $WRAPPER"

export ANTIGRAVITY_PLUGIN_DATA_DIR="$DATA_DIR"
export PYTHONPATH="$INSTALL_DIR/src"

"$PYTHON_BIN" -m antigravity_plugin init --json >/dev/null
echo "[OK] Banco local e catalogo inicializados"

"$PYTHON_BIN" -m antigravity_plugin sync-agents --json >/dev/null 2>&1 || true
echo "[OK] Agentes locais (OpenCode / Claude / Antigravity MCP) sincronizados"

STARTED=0
if [[ "$NO_SYSTEMD" -eq 0 ]] && [[ "$(uname -s)" == "Linux" ]] && command -v systemctl >/dev/null 2>&1; then
  mkdir -p "$(dirname "$UNIT_FILE")"
  cat > "$UNIT_FILE" <<EOF
[Unit]
Description=Antigravity plugin canalqb (gateway local)
After=network-online.target

[Service]
Type=simple
Environment="ANTIGRAVITY_PLUGIN_DATA_DIR=$DATA_DIR"
Environment="PYTHONPATH=$INSTALL_DIR/src"
ExecStart=$PYTHON_BIN -m antigravity_plugin serve --port $PORT
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
EOF
  if systemctl --user daemon-reload >/dev/null 2>&1 && systemctl --user enable --now antigravity-plugin.service >/dev/null 2>&1; then
    STARTED=1
    echo "[OK] Servico systemd --user ativado e iniciado"
  fi
fi

if [[ "$STARTED" -eq 0 ]]; then
  LOG_FILE="$DATA_DIR/gateway-linux.log"
  nohup "$PYTHON_BIN" -m antigravity_plugin serve --port "$PORT" >"$LOG_FILE" 2>&1 &
  echo "[OK] Gateway iniciado em segundo plano (PID $!, log: $LOG_FILE)"
fi

sleep 2
if "$PYTHON_BIN" -c "import urllib.request; r=urllib.request.urlopen('http://127.0.0.1:$PORT/api/status', timeout=5); assert r.status==200" 2>/dev/null; then
  echo "[OK] API local respondendo em http://127.0.0.1:$PORT/"
else
  echo "[!] A API ainda esta inicializando; verifique http://127.0.0.1:$PORT/api/status"
fi

echo ""
echo "Painel Web  : http://127.0.0.1:$PORT/"
echo "Gateway /v1 : http://127.0.0.1:$PORT/v1"
echo "Anthropic   : http://127.0.0.1:$PORT/v1/messages"
