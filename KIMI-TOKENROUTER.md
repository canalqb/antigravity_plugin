# Kimi Code + TokenRouter — como configurar (sem shim)

> Documento criado em 12/12/2026. Documento irmão: `KIMI-NVIDIA.md`.
> Aqui a pergunta principal é: **o TokenRouter usa a mesma tecnologia?**
> Resposta: usa o mesmo tipo de provedor (`openai`), mas **não precisa do shim**
> — ele aceita o `prompt_cache_key` que a NVIDIA recusa.

---

## 1. Resumo

| Pergunta | Resposta |
| --- | --- |
| O TokenRouter fala o protocolo OpenAI? | Sim (`https://api.tokenrouter.com/v1`) |
| O Kimi Code aceita um provedor assim? | Sim, `type = "openai"` |
| Precisa do shim do `prompt_cache_key`? | **Não** — o TokenRouter aceita o campo (HTTP 200) |
| Precisa de proxy local, Python ou auto-start? | Não |
| Chave usada | a mesma que o OpenCode usa (`sk-...`) |

Ou seja: no TokenRouter a configuração é **direta**, em um bloco de TOML, sem
nenhuma peça intermediária.

---

## 2. Evidência: o TokenRouter aceita o pacote do Kimi

Testes feitos contra `POST https://api.tokenrouter.com/v1/chat/completions`
(modelo `deepseek/deepseek-v4.1-flash-1017-free`, 12/12/2026):

| Pedido | Resultado |
| --- | --- |
| sem `prompt_cache_key` (base) | **200** |
| com `prompt_cache_key` | **200** |
| com `stream: true` (SSE) | **200** |
| com `stream` + `prompt_cache_key` | **200** |
| com `reasoning_effort` + `prompt_cache_key` | **200** |
| com `stream_options: {include_usage: true}` | **200** |
| com `tools` + `tool_choice` | **200** |
| com `parallel_tool_calls` | **200** |
| com `max_completion_tokens` | **200** |
| pacote completo (cache_key + stream + stream_options + reasoning_effort) | **200** |

Compare com a NVIDIA, onde **o mesmo campo** devolve 400. É por isso que lá
existe shim e aqui não.

### 2.1 Teste de ponta a ponta dentro do Kimi

Procedimento reversível: cópia do `config.toml`, bloco do TokenRouter
acrescentado, teste, e restauração verificada por hash.

```text
kimi doctor        -> All checked config files are valid
kimi provider list -> tokenrouter  type=openai  models=1
kimi --model tokenrouter/deepseek-free -p "Responda apenas: OK"  ->  OK
```

Depois o `config.toml` foi restaurado (SHA-256 idêntico ao original). Nenhuma
configuração permanente foi alterada para este teste.

---

## 3. Configuração (copiar e colar)

Acrescente ao final de `C:\Users\<voce>\.kimi-code\config.toml`:

```toml
[providers.tokenrouter]
type = "openai"
base_url = "https://api.tokenrouter.com/v1"
api_key = "sk-SUA_CHAVE_AQUI"

[models."tokenrouter/deepseek-free"]
provider = "tokenrouter"
model = "deepseek/deepseek-v4.1-flash-1017-free"
max_context_size = 1048576
display_name = "DeepSeek V4.1 Flash (TokenRouter, gratuito)"
capabilities = ["tool_use"]
```

Regras que fazem diferença:

- `base_url` é o **endereço base** (`.../v1`), **sem** `/chat/completions`.
- `model` é o identificador **exato** devolvido por `GET /v1/models`.
- `provider` do bloco `[models."..."]` tem de ser o nome do bloco
  `[providers.tokenrouter]`.
- O alias antes da barra (`tokenrouter/deepseek-free`) é livre; é ele que você
  digita no `--model` e o que aparece no seletor.

Opcional — usar como padrão (no topo do arquivo, antes das seções):

```toml
default_model = "tokenrouter/deepseek-free"
```

---

## 4. Quais modelos existem hoje (e quais funcionam)

`GET /v1/models` devolve 8 modelos, mas só **um** tem cota liberada na conta
atual. Medido com pedido real de geração:

| identificador | estado |
| --- | --- |
| `deepseek/deepseek-v4.1-flash-1017-free` | **funciona (200)** |
| `deepseek/deepseek-v4.1-flash-1017` | 403, cota insuficiente |
| `deepseek/deepseek-v4.1-flash` | 403, cota insuficiente |
| `deepseek/deepseek-v4-pro` | 403, cota insuficiente |
| `deepseek/deepseek-v4-pro-0813` | 403, cota insuficiente |
| `deepseek/deepseek-v4-flash-0731` | 403, cota insuficiente |
| `deepseek/deepseek-v3.2` | 403, cota insuficiente |
| `deepseek/deepseek-v4-flash-vision-exp` | 403, cota insuficiente |

Depois de recarregar a conta, crie um bloco `[models."tokenrouter/..."]` para
cada modelo que você quiser — o formato é o mesmo do exemplo acima.

### 4.1 Descobrir o catálogo e a cota por linha de comando

```powershell
$k = "sk-SUA_CHAVE"
Invoke-RestMethod -Uri "https://api.tokenrouter.com/v1/models" `
  -Headers @{ Authorization = "Bearer $k" } | Select-Object -ExpandProperty data |
  Select-Object id
```

---

## 5. Testando

```powershell
kimi doctor                                             # config valida
kimi provider list                                      # tokenrouter type=openai models=1
kimi --model tokenrouter/deepseek-free -p "Responda apenas: OK"
```

Se responder `OK`, está funcionando de ponta a ponta.

> O Kimi imprime a versão no erro padrão; no PowerShell isso aparece como
> `NativeCommandError`, mesmo quando a resposta veio certa. Olhe o texto da
> resposta, não o código de saída.

---

## 6. Detalhes que evitam dor de cabeça

- **Raciocínio consome tokens.** O modelo gratuito devolve `reasoning_content`
  antes do texto. Com `max_tokens` muito baixo a resposta chega vazia
  (`finish_reason: "length"`). Em uso normal, deixe o Kimi controlar o limite.
- **Streaming funciona** (SSE) — testado com e sem `prompt_cache_key`.
- **Ferramentas funcionam** — `tools`, `tool_choice` e `parallel_tool_calls`
  retornaram 200.
- **Contexto**: `max_context_size = 1048576` é a estimativa da família DeepSeek
  V4.1 usada também no OpenCode; o provedor não publica o limite.
- **Não use** `provider = "tokenrouter"` inventando um tipo novo: no Kimi o tipo
  válido é `openai`.
- Nada aqui conflita com o Antigravity: são dois clientes diferentes lendo a
  mesma conta.

---

## 7. E se um dia aparecer 400 "Unsupported parameter"?

Aí o TokenRouter teria passado a recusar algum campo — e a mesma tecnologia do
NVIDIA resolveria. Receita (segunda instância do shim, sem tocar na de 8878):

1. Copie `~\.kimi-code\proxy\nvidia_shim.py` para `tokenrouter_shim.py`.
2. Altere só duas constantes:

```python
LISTEN_PORT = 8879
UP_HOST = "api.tokenrouter.com"
```

3. Inicie: `pythonw %USERPROFILE%\.kimi-code\proxy\tokenrouter_shim.py`
4. No `config.toml`, troque o `base_url` do provedor para
   `http://127.0.0.1:8879/v1`.
5. Teste `http://127.0.0.1:8879/health` (200) e repita o `kimi -p`.

O resto do shim já serve: ele repassa `Authorization`, streaming e ferramentas, e
remove apenas `prompt_cache_key`.

---

## 8. Solução de problemas

| Sintoma | Causa | Correção |
| --- | --- | --- |
| `401` | chave inválida | confira o `sk-...` no `api_key` |
| `403` `insufficient_user_quota` | modelo fora da cota | use o `-free` ou recarregue a conta |
| `404` | `model` com nome errado | copie o `id` exato de `/v1/models` |
| `connection refused` | `base_url` com porta local por engano | use `https://api.tokenrouter.com/v1` |
| Resposta vazia | `max_tokens` baixo demais (gastou no raciocínio) | aumente o limite |
| Modelo não aparece no `/model` | bloco `[models."..."]` ausente | acrescente e rode `kimi doctor` |
| 400 `Unsupported parameter` | provedor passou a recusar um campo | ver a Seção 7 (shim) |

---

## 9. Segurança

- A chave fica no `config.toml` (fora deste documento, fora do shim).
- Se a chave aparecer em conversa ou repositório, considere vazada e rotacione.
- O tráfego vai direto para `api.tokenrouter.com` por TLS — não há proxy local
  no caminho.

---

## 10. Diferenças em relação ao NVIDIA (resumo)

| Item | NVIDIA | TokenRouter |
| --- | --- | --- |
| Tipo no Kimi | `openai` | `openai` |
| Endereço usado pelo Kimi | `http://127.0.0.1:8878/v1` (shim) | `https://api.tokenrouter.com/v1` (direto) |
| `prompt_cache_key` | rejeitado (400) | aceito (200) |
| Precisa de Python/shim | sim | não |
| Auto-start no Windows | sim (`.cmd` no Startup) | não |
| Streaming / ferramentas | ok (via shim) | ok (direto) |
| Modelos disponíveis hoje | 10 configurados | 8 no catálogo, 1 com cota |
