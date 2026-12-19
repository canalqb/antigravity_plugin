# Kimi Code + NVIDIA — como configurar (com o shim de `prompt_cache_key`)

> Documento criado em 12/12/2026. Cobre a instalação que já está funcionando
> nesta máquina: **Kimi Code CLI 2.8.1** usando os modelos da **NVIDIA**
> (`https://integrate.api.nvidia.com/v1`) através de um proxy local.
> Documento irmão para o TokenRouter: `KIMI-TOKENROUTER.md`.

---

## 1. Resumo em uma frase

O Kimi Code fala o protocolo OpenAI, mas **sempre** envia o campo
`prompt_cache_key`; a NVIDIA rejeita campos desconhecidos com HTTP 400. Um
mini-proxy local (shim) apaga **só esse campo** e repassa o resto intacto.

---

## 2. Por que o shim é necessário

- O Kimi (desde a versão 0.29.0) inclui `prompt_cache_key = <id da sessão>` em
  toda requisição para provedores do tipo `openai`.
- O endpoint da NVIDIA responde:

```json
HTTP 400
{"message":"Validation: Unsupported parameter(s): `prompt_cache_key`","type":"Bad Request","code":400}
```

- No Kimi isso aparece como `Error: [provider.api_error] 400 status code (no body)`
  — mesmo com `kimi doctor` dizendo que a configuração está válida.
- Não existe opção de configuração, variável de ambiente ou plugin para desligar
  o envio desse campo. O mesmo pedido **sem** o campo retorna 200; **com** o
  campo retorna 400. Daí o shim.

---

## 3. Como funciona por dentro

```text
kimi.exe ──> http://127.0.0.1:8878/v1   (shim local, Python)
                │ remove apenas "prompt_cache_key" do corpo JSON
                │ repassa Authorization, tools, reasoning_effort, streaming SSE...
                └──> https://integrate.api.nvidia.com/v1/chat/completions
```

- Escuta **somente** em `127.0.0.1:8878` (nada exposto na rede).
- **Não** guarda a chave: apenas repassa o cabeçalho `Authorization` que o Kimi
  envia (a chave fica no `config.toml`).
- Não grava requisições em disco.
- Se a porta já estiver ocupada, sai em silêncio (idempotente).

Arquivo do shim nesta máquina:

```text
%USERPROFILE%\.kimi-code\proxy\nvidia_shim.py   (4.672 bytes)
constantes: LISTEN_PORT = 8878 | UP_HOST = integrate.api.nvidia.com
            STRIP_PARAMS = {"prompt_cache_key"}
```

---

## 4. Estado verificado nesta máquina (12/12/2026)

| Item | Resultado |
| --- | --- |
| Versão do Kimi | `2.8.1` |
| Shim ativo | `GET http://127.0.0.1:8878/health` → **200** |
| Instâncias do shim | **1** (duplicidade corrigida em 12/12/2026) |
| Provedor reconhecido | `kimi provider list` → `nvidia  type=openai  models=10` |
| Modelo padrão | `nvidia/nemotron-3.5-super-vl-120b-a12b` |
| Teste real de geração | `kimi --model nvidia/mistral-large-4 -p "Responda apenas: OK"` → **OK** |
| Modelo padrão (sem `--model`) | `kimi -p "Responda apenas: OK"` → **OK** |
| `kimi doctor` | `All checked config files are valid` |

---

## 5. Pré-requisitos

| Requisito | Como verificar |
| --- | --- |
| Windows | — |
| **Kimi Code** 2.0.x ou superior | `kimi --version` (aqui: 2.8.1) |
| **Python 3.10+** com `pythonw.exe` | `where.exe pythonw` |
| Chave da NVIDIA (`nvapi-...`) | <https://build.nvidia.com> |
| PowerShell | já vem no Windows |

O `.cmd` de auto-início procura o `pythonw.exe` em até três lugares, nesta
ordem:

```text
1) C:\Program Files\Python313\pythonw.exe          (instalação padrão)
2) %LOCALAPPDATA%\Python\bin\pythonw.exe           (instalação por usuário)  <-- usada aqui
3) pythonw.exe do PATH                             (último recurso)
```

Confira com `where.exe pythonw`.

---

## 6. Instalação automática (kit em `Desktop\kimi-nvidia`)

O kit original está em `%USERPROFILE%\Desktop\kimi-nvidia`. Com o PowerShell
aberto nessa pasta:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1
```

O instalador faz, nesta ordem:

1. recria `~\.kimi-code\workspaces.json` (libera travas de antivírus que causam
   `EPERM` ao abrir o Kimi);
2. copia `nvidia_shim.py` para `~\.kimi-code\proxy\`;
3. copia `kimi-nvidia-shim.cmd` para a pasta **Startup** do Windows;
4. adiciona o bloco do provedor no `~\.kimi-code\config.toml` (se ainda não existir);
5. sobe o shim e faz a verificação de saúde.

Saída esperada:

```text
[ok] workspaces.json recriado
[ok] shim copiado: C:\Users\<voce>\.kimi-code\proxy\nvidia_shim.py
[ok] auto-inicio:   ...\Startup\kimi-nvidia-shim.cmd
[ok] config.toml criado com o bloco nvidia
[ok] shim respondendo em http://127.0.0.1:8878
```

---

## 7. Instalação manual (3 arquivos + 1 bloco)

1. Copie `nvidia_shim.py` para `C:\Users\<voce>\.kimi-code\proxy\` (crie a pasta).
2. Copie `kimi-nvidia-shim.cmd` para a pasta Startup: cole `shell:startup` na
   barra de endereços do Explorer.
3. Acrescente o bloco abaixo ao final de `~\.kimi-code\config.toml`, trocando a
   chave pela sua.
4. Dê dois cliques no `.cmd` (ou reinicie o Windows) e valide pela Seção 9.

---

## 8. Configuração do `~/.kimi-code/config.toml`

### 8.1 Provedor (obrigatório)

```toml
[providers.nvidia]
type = "openai"
# o base_url aponta para o shim, nunca direto para a NVIDIA
base_url = "http://127.0.0.1:8878/v1"
api_key = "nvapi-SUA_CHAVE_AQUI"
```

### 8.2 Modelos (um bloco por modelo)

```toml
[models."nvidia/mistral-large-4"]
provider = "nvidia"
model = "mistralai/mistral-large-4-1t-a52b"
max_context_size = 131072
display_name = "Mistral Large 4 1T (NVIDIA)"
capabilities = ["tool_use"]
```

Campos que importam:

| Campo | O que faz |
| --- | --- |
| `provider` | nome do bloco `[providers.X]` |
| `model` | identificador **exato** do catálogo da NVIDIA |
| `max_context_size` | contexto declarado ao Kimi (o real pode ser maior) |
| `display_name` | o que aparece no seletor do Kimi |
| `capabilities` | `tool_use`, `image_in`, `thinking`… |
| `support_efforts` / `default_effort` / `off_effort` | níveis de raciocínio (`low/high/max`, `none`) |

### 8.3 Modelo padrão (opcional)

No topo do arquivo, antes de qualquer seção:

```toml
default_model = "nvidia/nemotron-3.5-super-vl-120b-a12b"
```

### 8.4 Modelos NVIDIA já configurados nesta máquina

Todos com `tool_use` (o tool-calling foi verificado):

| alias no Kimi | identificador externo | observação |
| --- | --- | --- |
| `nvidia/mistral-large-4` | `mistralai/mistral-large-4-1t-a52b` | verificado 200 |
| `nvidia/nemotron-3-ultra-550b` | `nvidia/nemotron-3-ultra-550b-a55b` | 1M de contexto |
| `nvidia/nemotron-3.5-lightning-30b` | `nvidia/nemotron-3.5-lightning-30b-a3b` | rápido |
| `nvidia/nemotron-3.5-bolt-e4b` | `nvidia/nemotron-3.5-bolt-e4b` | leve |
| `nvidia/nemotron-3.5-super-vl-120b-a12b` | `nvidia/nemotron-3.5-super-vl-120b-a12b` | visão; **padrão atual** |
| `nvidia/minimax-m3.1-flash` | `minimaxai/minimax-m3.1-flash` | tool-call OK |
| `nvidia/kimi-k3.1-pro` | `moonshotai/kimi-k3.1-pro` | 1M de contexto, visão |
| `nvidia/poolside-laguna-xs` | `poolside/laguna-xs-2.1` | verificado 200 |
| `nvidia/step-5-preview` | `stepfun-ai/step-5-preview` | verificado 200 |
| `nvidia/nemotron-3-nano-omni-30b` | `nvidia/nemotron-3-nano-omni-30b-a3b-reasoning` | sem tool-call confirmado |

> **Atenção ao kit antigo:** o `config-snippet.toml` que acompanha o kit aponta
> para `z-ai/glm-5.3` com o alias `nvidia/glm53`. Esse modelo **foi encerrado
> pela NVIDIA (erro 410) em 28/10/2026**. Não use o snippet como está; use os
> modelos da tabela acima, que estão ativos.

---

## 9. Testando se funcionou

```powershell
Invoke-WebRequest http://127.0.0.1:8878/health -UseBasicParsing   # StatusCode 200
kimi doctor                                                      # config valida
kimi provider list                                               # nvidia type=openai models=10
kimi --model nvidia/mistral-large-4 -p "Responda apenas: OK"      # deve responder OK
```

O teste de geração é o que prova de ponta a ponta. Só o "teste de conexão" não
prova cota nem streaming.

---

## 10. Trocar a chave da NVIDIA

1. Gere/revogue a chave em <https://build.nvidia.com>.
2. Edite **apenas** `api_key` em `~\.kimi-code\config.toml`.
3. Nada mais precisa mudar — o shim não guarda chave e não precisa reiniciar.

---

## 11. Solução de problemas

| Sintoma | Causa | Correção |
| --- | --- | --- |
| `connection refused` / `fetch failed` | shim não está rodando | rode o `.cmd` do Startup ou `pythonw %USERPROFILE%\.kimi-code\proxy\nvidia_shim.py`; confira `/health` |
| Volta o `400 status code (no body)` | `base_url` apontando direto para a NVIDIA | troque para `http://127.0.0.1:8878/v1` |
| `401` / `Unauthorized` | chave inválida ou revogada | troque o `api_key` (o shim repassa o cabeçalho como está) |
| `400` com `Unsupported parameter` de outro campo | a NVIDIA passou a recusar mais um parâmetro | acrescente o nome ao conjunto `STRIP_PARAMS` no `nvidia_shim.py` |
| Modelo não aparece no `/model` | bloco `[models."..."]` ausente ou `provider` errado | confira o bloco e rode `kimi doctor` |
| Shim não sobe | porta 8878 ocupada | mude `LISTEN_PORT` no `nvidia_shim.py` **e** o `base_url` no config |
| **Dois** processos `pythonw` do shim | havia **dois** auto-starts: `kimi-nvidia-shim.cmd` e `start_shim.lnk` (→ `~\.kimi-code\start_shim.bat`) | **corrigido em 12/12/2026**: o `.lnk` foi movido para `~\.kimi-code\auto-start-desativado\`; restou só o `.cmd` |
| `EPERM ... watch 'workspaces.json'` | antivírus segurando o arquivo (não fatal) | recrie o arquivo (o instalador faz) ou exclua a pasta do Defender |

> Histórico desta máquina: existiam **duas** entradas de auto-início ligando o
> mesmo shim, o que gerava dois processos `pythonw` na porta 8878 (funcionava
> porque o servidor usa `allow_reuse_address`). Em 12/12/2026 a entrada
> `start_shim.lnk` e o seu `start_shim.bat` foram movidos para
> `~\.kimi-code\auto-start-desativado\`, o processo duplicado foi encerrado e o
> `kimi-nvidia-shim.cmd` passou a resolver o `pythonw.exe` em três tentativas
> (instalação padrão → instalação por usuário → PATH). Estado atual: **1**
> processo, `/health` = 200, teste de geração **OK**.

---

## 12. Remoção

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\uninstall.ps1
```

O `uninstall.ps1` remove o auto-início, encerra o shim e apaga
`~\.kimi-code\proxy\nvidia_shim.py`. Ele **não** mexe no `config.toml`; para
voltar a falar direto com a NVIDIA (e o erro 400 voltar), use:

```toml
[providers.nvidia]
type = "openai"
base_url = "https://integrate.api.nvidia.com/v1"
api_key = "nvapi-..."
```

---

## 13. Segurança

- Nenhuma chave acompanha o kit: a chave fica no `config.toml`.
- O `config.toml` guarda a chave em **texto puro** — restrinja o acesso à pasta
  `~\.kimi-code\` à sua conta de usuário.
- Chave exposta em conversa/site público deve ser considerada vazada: revogue e
  gere outra.
- O shim escuta só em loopback, não registra requisições e remove um único campo.
  Todo o tráfego vai para `integrate.api.nvidia.com` por TLS.

---

## 14. Limites conhecidos

- O shim depende de o Kimi enviar `prompt_cache_key`. Se a Moonshot corrigir
  isso, o shim deixa de ser necessário (acompanhe
  <https://github.com/MoonshotAI/kimi-code/issues>).
- Modelos encerrados pela NVIDIA (410) não voltam só por configuração — é
  preciso trocar o `model` no bloco.
- `max_context_size` no Kimi é uma declaração; o limite real é o do provedor.
