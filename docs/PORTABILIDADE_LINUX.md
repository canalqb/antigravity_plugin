# Uso no Linux e portabilidade — Antigravity CanalQb

Validado em 27/12/2026 contra o código atual (`src/antigravity_plugin/`).
Baseado nas propostas `nao_enviar_para_github/opencode-linux.md` e
`nao_enviar_para_github/instalacao.md`, com os pontos conferidos no código.

## O que funciona hoje (modo gateway)

- O núcleo é Python puro (biblioteca padrão + SQLite), sem dependências `pip`.
- Subir o servidor/gateway local na porta 50998:

```bash
ANTIGRAVITY_PLUGIN_DATA_DIR="$HOME/.local/share/antigravity-plugin-canalqb" \
PYTHONPATH=src python3 -m antigravity_plugin serve --port 50998
```

- Endpoints servidos em `127.0.0.1:50998`: `GET /v1/models`,
  `POST /v1/chat/completions` (OpenAI-compatible), `POST /v1/messages` e
  `POST /v1/messages/count_tokens` (Anthropic-compatible) e a interface web em
  `http://127.0.0.1:50998/`.
- O bind é somente em `127.0.0.1`; não expor sem autenticação.
- Não se aplicam no Linux: bandeja/systray em PowerShell, instalador `.ps1`,
  integração com o Antigravity IDE e o complemento Node `antigravity-add-model`.
  A interface web cobre a gestão de provedores, tokens e modelos.
- Evidência da proposta: o servidor subiu em Linux com Python 3.14 e stdlib,
  com `GET /api/status` e `GET /v1/models` respondendo 200 (lista vazia sem
  catálogo/tokens), `POST /v1/chat/completions` devolvendo `404 model_not_found`
  para modelo inexistente (comportamento esperado) e `POST /api/sync` OK. O
  código revisado é coerente com esse resultado (o addon Node só é chamado sob
  demanda; `_run_node` devolve código 127 quando `node` não existe).

### OpenCode no Linux

O módulo `opencode_integration.py` grava o provedor `antigravity-canalqb`
apontando para `http://127.0.0.1:50998/v1` (formato `provider` singular, igual
ao usado no Windows). Trecho equivalente:

```jsonc
"provider": {
  "antigravity-canalqb": {
    "npm": "@ai-sdk/openai-compatible",
    "name": "Antigravity CanalQb (gateway local)",
    "options": {
      "baseURL": "http://127.0.0.1:50998/v1",
      "apiKey": "local"
    },
    "models": {
      "ID_DO_MODELO_AQUI": {
        "name": "Nome de exibição"
      }
    }
  }
}
```

Os IDs vêm de `GET http://127.0.0.1:50998/v1/models`. A proposta cita um
formato "OpenCode V2" com bloco `providers` e `discovery`; esse formato **não
foi verificado** neste projeto e não deve ser adotado sem teste na versão do
OpenCode em uso.

## Bloqueios reais para uso pleno no Linux (pendentes de correção)

1. **`security.py`** — `import ctypes.wintypes` e `_DATA_BLOB` com `wt.DWORD`
   estão no nível do módulo. Fora do Windows, `protect()` cai no prefixo `b64:`,
   que é apenas ofuscação, não criptografia. Antes de corrigir, não armazenar
   tokens reais em Linux; a correção deve proteger segredos com armazenamento
   do sistema (SecretService/keyring) ou chave local com permissão restrita.
2. **`startup.py`** — `_winreg()` importa `winreg` dentro de `set_startup`,
   `is_startup_enabled` e `read_uninstall_info`, mas os `except` capturam só
   `OSError`; no Linux essas funções levantam `ModuleNotFoundError`. Devem
   responder "não suportado" (no-op) fora do Windows.
3. **`paths.py`** — sem `ANTIGRAVITY_PLUGIN_DATA_DIR`, `_local_appdata()` cai em
   `~/AppData/Local` no Linux. Usar a variável acima ou adotar XDG
   (`~/.local/share/antigravity-plugin-canalqb`).
4. **`proxy_manager.start_tray()`** — depende de `wscript.exe` e `.vbs`; no
   Linux retorna falha com mensagem, sem derrubar o servidor.
   `tray_running()` já retorna `False` fora do Windows.
5. **Pontos já protegidos por `os.name`** — `probe_support` (sondagem de
   hardware só no Windows), `proxy_manager.CREATE_NO_WINDOW`, `editors.py`
   (candidatos de executáveis) e `claude_integration._restart_desktop_app`.
   A integração do Claude Desktop com caminhos `%APPDATA%` continua
   Windows-only.

## Instalação no Windows

O instalador oficial é `install/INSTALADOR.ps1` (aceita `-Silent`, `-Port`,
`-Uninstall`, `-RemoveData`); o passo a passo resumido está no `README.md` e
no `LEIA-ME.txt`. Não há instalador Linux/Termux: no Linux só existe o modo
gateway rodando o código-fonte.
