# Guia completo do zero — Antigravity IDE com modelos NVIDIA e TokenRouter

> **Para um computador recém-formatado com Windows.** Este guia ensina, passo a
> passo, a instalar e configurar tudo o que o Antigravity IDE precisa para usar
> modelos próprios (NVIDIA e TokenRouter) através do proxy local
> `http://127.0.0.1:50999`, além da parte opcional de Python/fábrica de posts.
>
> Atualizado em 19/12/2026. Complementa o `README.md` desta pasta (instalação
> original de 12/12/2026), que descreve o pacote `INSTALAR.ps1` e o histórico
> da instalação.

---

## Sumário

1. [Visão geral](#1-visão-geral)
2. [Requisitos — o que instalar antes](#2-requisitos--o-que-instalar-antes)
3. [Mapa de pastas — onde salvar cada coisa](#3-mapa-de-pastas--onde-salvar-cada-coisa)
4. [Passo a passo — instalação do zero](#4-passo-a-passo--instalação-do-zero)
5. [Configurações adicionais](#5-configurações-adicionais)
6. [Verificação final](#6-verificação-final)
7. [Rotina depois de reiniciar o Windows](#7-rotina-depois-de-reiniciar-o-windows)
8. [Solução de problemas](#8-solução-de-problemas)
9. [Segurança, manutenção e reversão](#9-segurança-manutenção-e-reversão)
10. [Registro da máquina atual (19/12/2026)](#10-registro-da-máquina-atual-19122026)
11. [Referências](#11-referências)

---

## 1. Visão geral

O Antigravity IDE não aceita provedores de modelo arbitrários. O complemento
externo **`antigravity-add-model`** resolve isso:

```text
Antigravity IDE (Electron)
  |  settings.json:  jetski.cloudCodeUrl = http://127.0.0.1:50999
  v
Proxy local (Node.js) — %USERPROFILE%\antigravity-add-model
  |  lê  %USERPROFILE%\.gemini\antigravity\custom_models.json
  |  lê  %USERPROFILE%\.gemini\antigravity\custom_model_identities.json
  |  usa %USERPROFILE%\.gemini\antigravity\.model-credentials-key
  |  traduz o protocolo interno do IDE (Gemini/Cloud Code) para OpenAI
  v
  +--> https://integrate.api.nvidia.com/v1   (NVIDIA)
  +--> https://api.tokenrouter.com/v1        (TokenRouter)
```

O proxy escuta **somente em loopback** (`127.0.0.1`), na porta **50999**.

O que o guia instala, na ordem:

| Etapa | O que é | Obrigatório? |
| --- | --- | --- |
| 1 | Antigravity IDE | sim |
| 2 | Node.js 22.13+ | sim (o proxy é Node) |
| 3 | Git | sim (para clonar o complemento) |
| 4 | Complemento `antigravity-add-model` compilado | sim |
| 5 | Ajuste do IDE (`jetski.cloudCodeUrl`) | sim |
| 6 | Modelos e chaves em `custom_models.json` | sim |
| 7 | Proxy rodando + inicialização automática no Windows | sim |
| 8 | Python e projeto de posts/fábrica | opcional (só para a fábrica de posts) |

---

## 2. Requisitos — o que instalar antes

### 2.1 Windows

- Windows 10 ou 11, 64 bits, com PowerShell.
- Acesso à internet (para baixar o complemento e chamar os provedores).
- Conta de usuário normal; **não** é preciso administrador para o dia a dia
  (o `INSTALAR.ps1` e o proxy rodam no perfil do usuário).

### 2.2 Antigravity IDE

- Baixe em https://antigravity.google/download e instale.
- Versão verificada nesta máquina: **2.10.0** (Electron 1.107.0), instalada em
  `%LOCALAPPDATA%\Programs\Antigravity IDE\Antigravity IDE.exe`.
- Abra uma vez para concluir a instalação e depois **feche** antes de aplicar o
  ajuste do complemento.
- O login Google do IDE pode ser feito depois, ao abrir pela primeira vez para
  uso.

### 2.3 Node.js (obrigatório)

O proxy local e o complemento são escritos em **Node.js** — é o requisito mais
importante depois do IDE.

- Versão mínima: **22.13** (recomendada LTS 22 ou 24).
- Versão verificada nesta máquina: **v24.11.0**, em
  `C:\Program Files\nodejs\node.exe`; npm **11.6.1**.
- Instalação: baixe o instalador 64 bits em https://nodejs.org (LTS) ou use
  `winget install OpenJS.NodeJS.LTS`.
- Confira em um PowerShell novo:

```powershell
node -v    # v22.13+ (ex.: v24.11.0)
npm -v     # ex.: 11.6.1
```

> O Node precisa estar no `PATH` do usuário — o VBS de auto-inicialização
> usa o caminho absoluto `C:\Program Files\nodejs\node.exe`.

### 2.4 Git

- Necessário para clonar o repositório do complemento.
- Instale de https://git-scm.com/download/win (ou `winget install Git.Git`).
- Versão verificada nesta máquina: **2.55.0.windows.3**.

```powershell
git --version
```

### 2.5 Python — qual usar e para quê (opcional)

> **Importante:** o Antigravity + proxy **não usam Python**. Python só é
> necessário para o projeto da fábrica de posts (`%USERPROFILE%\Desktop\postagens`)
> e seus scripts auxiliares (`Scripts\*.py`). Se você só quer o Antigravity,
> pule para o item 2.6.

Nesta máquina existem três instalações:

| Versão | Caminho | Para quê |
| --- | --- | --- |
| **3.15.2** (padrão do `PATH`) | `%LOCALAPPDATA%\Python\pythoncore-3.15-64\python.exe` (atalho em `...\Python\bin\python.exe`) | **Usar esta** para `python -X utf8 Scripts\gerar_post.py`, `validar_post_v96.py`, `gerar_spec.py`, `fabrica_posts.py` e `iniciar_fabrica.bat` (via `pythonw`). Esses scripts usam **somente a biblioteca padrão**. |
| 3.11.9 | `%LOCALAPPDATA%\Python\pythoncore-3.11-64\python.exe` | Usar para scripts de extração/OCR: possui `fitz` (PyMuPDF), `pypdf`, `pytesseract`, `PIL`, `requests`, `bs4`, `dotenv`. |
| 3.8.10 (legado) | `C:\Program Files\Python38\python.exe` | Não usar. |

- O comando `python` no `PATH` resolve para o shim
  `%LOCALAPPDATA%\Python\bin\python.exe`, que aponta para a 3.15.2.
  O `iniciar_fabrica.bat` chama `pythonw -X utf8 "Scripts\fabrica_posts.py"`,
  que usa o shim equivalente (`...\Python\bin\pythonw.exe` → 3.15.2).
- Verificação:

```powershell
python --version     # Python 3.15.2 (nesta máquina)
where.exe python     # mostra bin\python.exe primeiro
python -c "import sys; print(sys.executable)"
```

**Em um computador recém-formatado, instale o Python:**

1. Baixe em https://www.python.org/downloads/ (3.11.x ou 3.15.x, 64 bits).
2. Marque **"Add python.exe to PATH"** na instalação.
3. Confirme com `python --version` em um PowerShell novo.
4. Instale os pacotes opcionais (para OCR/PDF e utilidades):

```powershell
python -m pip install --upgrade pip
python -m pip install pymupdf pypdf pytesseract pillow requests beautifulsoup4 lxml python-dotenv
```

5. Para OCR de imagens/PDF, instale também o **Tesseract-OCR** (nesta máquina
   em `C:\Program Files\Tesseract-OCR\tesseract.exe`).

Pacotes por função dos scripts:

| Script | Dependência extra |
| --- | --- |
| `gerar_post.py`, `validar_post_v96.py`, `gerar_spec.py`, `revisar_posts.py`, `fabrica_posts.py` | nenhuma (só stdlib) |
| `extrair_livro.py`, `inspecionar_livros.py` | `pypdf` (ou `PyPDF2`) |
| `ocr_paginas.py`, `ocr_paginas_resume.py` | `fitz` (PyMuPDF), `pytesseract`, `PIL` + Tesseract-OCR |

### 2.6 Contas e chaves de API dos modelos

Você precisa de chaves nos provedores que vai usar:

| Provedor | Onde criar a chave | Formato | Endereço-base |
| --- | --- | --- | --- |
| NVIDIA | https://build.nvidia.com (perfil → API keys) | `nvapi-...` | `https://integrate.api.nvidia.com/v1` |
| TokenRouter | https://tokenrouter.com (painel) | `sk-...` | `https://api.tokenrouter.com/v1` |

- Guarde as chaves em um gerenciador de senhas / variável de ambiente.
- **Nunca** coloque as chaves em arquivos compartilhados, prints ou repositórios.
- O modelo gratuito do TokenRouter confirmado por teste real de geração é o
  `deepseek/deepseek-v4.1-flash-1017-free` (o catálogo atual desta máquina usa
  `deepseek/deepseek-v4.1-flash-1214-free` — veja o item 4.6); os demais
  modelos TokenRouter da conta exigiram saldo (HTTP 403).
- Variáveis de ambiente usadas nesta máquina (somente os **nomes**; os valores
  ficam em `HKCU\Environment` no Registro do Windows):

  `NVIDIA_API_KEY`, `NVIDIA_API_KEY_2`, `NVIDIA_API_KEY_3`, `NVIDIA_API_KEY_4`,
  `TOKENROUTER_API_KEY`, `EXA_API_KEY`, `TAVILY_API_KEY`, `GOOGLE_API_KEY`.

  Para gravar (exemplo, PowerShell novo depois para herdar a variável):

  ```powershell
  setx NVIDIA_API_KEY "nvapi-SUA_CHAVE_AQUI"
  setx TOKENROUTER_API_KEY "sk-SUA_CHAVE_AQUI"
  ```

  No OpenCode (`%USERPROFILE%\.config\opencode\opencode.jsonc`) essas chaves
  são referenciadas por `{env:NVIDIA_API_KEY}` e `{env:TOKENROUTER_API_KEY}`.
  Para o **proxy do Antigravity**, as chaves ficam em `custom_models.json`
  (item 4.4).

---

## 3. Mapa de pastas — onde salvar cada coisa

Use `%USERPROFILE%` = `%USERPROFILE%` nesta máquina.

| O quê | Caminho | Observação |
| --- | --- | --- |
| Antigravity IDE | `%LOCALAPPDATA%\Programs\Antigravity IDE` | instalação oficial |
| Configurações do IDE | `%APPDATA%\Antigravity IDE\User\settings.json` | recebe `jetski.cloudCodeUrl` |
| Complemento (repo + compilação) | `%USERPROFILE%\antigravity-add-model` | `git clone` + `npm ci` + `npm run build` |
| Dados de modelos do complemento | `%USERPROFILE%\.gemini\antigravity` | pasta padrão (`--data-dir`) |
| Modelos e chaves | `%USERPROFILE%\.gemini\antigravity\custom_models.json` | **fonte da verdade** (UTF-8 sem BOM) |
| Identidades nativas | `%USERPROFILE%\.gemini\antigravity\custom_model_identities.json` | gerado pelo proxy (só corrigir se inválido) |
| Chave local de criptografia | `%USERPROFILE%\.gemini\antigravity\.model-credentials-key` | não perca — sem ela as chaves não abrem |
| Estado/log do proxy | `%USERPROFILE%\.gemini\antigravity\.ide-proxy\` | `state.json`, `service.log` |
| Backups de modelos | `%USERPROFILE%\.gemini\antigravity\custom_models.json.bak-*` | restauração rápida |
| Auto-inicialização do proxy | `%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\Antigravity_Proxy.vbs` | criado no passo 4.7 |
| Kit de documentação | `%USERPROFILE%\Desktop\abc` | este guia, `README.md`, `INSTALAR.ps1` |
| Projeto da fábrica de posts | `%USERPROFILE%\Desktop\postagens` | opcional (seção 4.8) |
| Node.js | `C:\Program Files\nodejs\node.exe` | instalação padrão |
| Tesseract-OCR | `C:\Program Files\Tesseract-OCR\tesseract.exe` | opcional (OCR) |

---

## 4. Passo a passo — instalação do zero

### 4.0 Atalho: script de autoinstalação (`INSTALAR_DO_ZERO.ps1`)

O script `INSTALAR_DO_ZERO.ps1` desta pasta faz todo o roteiro abaixo
automaticamente. Para executar:

```powershell
cd "$HOME\Desktop\abc"
powershell -ExecutionPolicy Bypass -File .\INSTALAR_DO_ZERO.ps1
```

O que ele faz, em ordem:

1. valida Node.js 22.13+ e Git; se faltar e houver `winget`, instala
   (`OpenJS.NodeJS.LTS`, `Git.Git`) e adiciona ao `PATH` do usuário;
2. valida Python (opcional) e Tesseract-OCR; se faltar Python, tenta instalar
   via `winget` (`Python.Python.3.12`) e instala os pacotes Python opcionais
   (`pymupdf`, `pypdf`, `pytesseract`, `pillow`, `requests`, `beautifulsoup4`,
   `lxml`, `python-dotenv`); use `-SkipPythonDeps` para pular os pacotes;
3. procura o Antigravity IDE nos caminhos padrão;
4. clona `https://github.com/vahapogut/antigravity-add-model.git` em
   `%USERPROFILE%\antigravity-add-model`, roda `npm ci --ignore-scripts` e
   `npm run build`;
5. aplica o ajuste no IDE (`ide.mjs check` + `ide.mjs apply`);
6. grava `custom_models.json` com os 7 modelos do catálogo atual — pergunta as
   chaves NVIDIA e TokenRouter no terminal (ou receba por parâmetro); se o
   arquivo já existir, preserva (use `-Force` para reescrever, com backup);
7. repara `custom_model_identities.json` se houver índice inválido (faz backup);
8. sobe o proxy (`desktop-service.mjs start`);
9. cria o `Antigravity_Proxy.vbs` na pasta Startup;
10. valida com `doctor.mjs`, `ide.mjs status`, `desktop-service.mjs status` e
    `POST /v1internal:fetchAvailableModels`.

Parâmetros úteis:

| Parâmetro | Para quê |
| --- | --- |
| `-NvidiaKey "nvapi-..."` | informa a chave NVIDIA sem prompt |
| `-TokenRouterKey "sk-..."` | informa a chave TokenRouter sem prompt |
| `-Force` | reescreve `custom_models.json` e refaz instalação/compilação |
| `-Repatch` | reaplica o ajuste do IDE (feche o IDE antes) |
| `-SkipPythonDeps` | não instala os pacotes Python opcionais |
| `-SkipStartup` | não cria o VBS de auto-inicialização |
| `-SkipService` | não sobe o proxy ao final |
| `-NoWinget` | não tenta instalar nada via winget (só valida e orienta) |
| `-ComFabrica` | registra também a fábrica de posts no logon |
| `-Remover` | reverte: restaura o settings do IDE, para o proxy e remove o VBS |

O script é compatível com Windows PowerShell 5.1 e está salvo em UTF-8 com BOM.
O passo a passo manual abaixo continua valendo para entender/executar cada
etapa individualmente. Faça na ordem; todos os comandos são para
**PowerShell**.

### Passo 4.1 — Instalar o Antigravity IDE e fechar

1. Baixe e instale o Antigravity IDE (https://antigravity.google/download).
2. Abra uma vez para concluir a instalação e depois **feche todas as janelas**
   (o ajuste do IDE exige o programa fechado).

Confira o executável:

```powershell
Test-Path "$env:LOCALAPPDATA\Programs\Antigravity IDE\Antigravity IDE.exe"
# True
```

### Passo 4.2 — Instalar Node.js e Git

1. Node.js 22.13+ (LTS) em https://nodejs.org — confirme `node -v` e `npm -v`.
2. Git em https://git-scm.com/download/win — confirme `git --version`.
3. Feche e reabra o PowerShell para o `PATH` ser atualizado.

### Passo 4.3 — Clonar e compilar o complemento

```powershell
cd $HOME
git clone https://github.com/vahapogut/antigravity-add-model.git
cd antigravity-add-model
npm ci --ignore-scripts
npm run build
```

- `git clone` cria a pasta `%USERPROFILE%\antigravity-add-model`.
- `npm ci --ignore-scripts` instala as dependências travadas no
  `package-lock.json` sem executar scripts de instalação.
- `npm run build` gera a pasta `dist\` usada pelo proxy.
- Resultado esperado: sem erros; `dist\standaloneService.js` e
  `dist\modelIdentity.js` existem.

Confira:

```powershell
Test-Path "$HOME\antigravity-add-model\dist\standaloneService.js"   # True
```

### Passo 4.4 — Aplicar o ajuste no Antigravity (IDE fechado)

```powershell
cd $HOME\antigravity-add-model
node scripts\ide.mjs check
node scripts\ide.mjs apply
node scripts\ide.mjs status
```

- `check` só lê; se recusar o formato da versão instalada, **pare** — não
  force.
- `apply` grava `"jetski.cloudCodeUrl": "http://127.0.0.1:50999"` no
  `settings.json` do IDE (e guarda cópia do original; em versões 2.10 também
  ajusta o launcher do hub). Reverta com `node scripts\ide.mjs restore`.
- `status` deve mostrar:

```json
{
  "resources": "%LOCALAPPDATA%\\Programs\\Antigravity IDE\\resources",
  "settings": "%APPDATA%\\Antigravity IDE\\User\\settings.json",
  "version": "1.107.0",
  "ideVersion": "2.10.0",
  "endpoint": "http://127.0.0.1:50999",
  "applied": true,
  "status": "configured",
  "managedEndpoint": "http://127.0.0.1:50999"
}
```

Se `applied` for `false`, rode `apply` de novo com o IDE fechado.

### Passo 4.5 — Criar/cadastrar os modelos (`custom_models.json`)

O arquivo fica em:

```
%USERPROFILE%\.gemini\antigravity\custom_models.json
```

**Regras do arquivo** (validadas pelo complemento):

- JSON em **UTF-8 sem BOM** (o PowerShell 5.1 escreve BOM com
  `Set-Content -Encoding UTF8`; use `[System.IO.File]::WriteAllText` com
  `UTF8Encoding($false)` ou um editor que salve sem BOM).
- `name` começa com `models/` e é único.
- `provider`: use `"custom"` para endereços genéricos compatíveis com OpenAI
  (ex.: TokenRouter); na lista interna existem atalhos como `"nvidia"`.
  `"provider": "tokenrouter"` é rejeitado (`Unsupported provider`).
- `apiFormat`: `"openai"` (também aceitos: `responses`, `anthropic`, `google`;
  para NVIDIA/TokenRouter use `openai`).
- `apiUrl`: sempre o endereço-base terminado em `/v1`, sem `/chat/completions`.
- `externalModelName`: identificador do modelo no provedor.
- `maxOutputTokens` **deve ser menor** que `contextWindow`.
- `timeout`: milissegundos, máximo 3.600.000 (1 hora).
- `enabled: false` = cadastrado, mas fora do seletor do IDE.
- `supportsVision`, `supportsThinking` são opcionais booleanos.

**Modelo mínimo (exemplo com placeholders — troque as chaves):**

```json
{
  "models": [
    {
      "name": "models/nvidia-nemotron",
      "displayName": "NVIDIA Nemotron",
      "description": "Modelo gratuito NVIDIA para teste",
      "provider": "custom",
      "apiFormat": "openai",
      "apiUrl": "https://integrate.api.nvidia.com/v1",
      "apiKey": "nvapi-SUA_CHAVE_AQUI",
      "externalModelName": "nvidia/nemotron-3-super-120b-a12b",
      "enabled": true,
      "timeout": 1800000,
      "contextWindow": 1048576,
      "maxOutputTokens": 32768,
      "supportsVision": false,
      "supportsThinking": true,
      "encrypted": false
    },
    {
      "name": "models/tokenrouter-deepseek-v4.1-flash-1214-free",
      "displayName": "TokenRouter gratuito | DeepSeek V4.1 Flash 1214",
      "description": "Modelo gratuito do TokenRouter",
      "provider": "custom",
      "apiFormat": "openai",
      "apiUrl": "https://api.tokenrouter.com/v1",
      "apiKey": "sk-SUA_CHAVE_AQUI",
      "externalModelName": "deepseek/deepseek-v4.1-flash-1214-free",
      "enabled": true,
      "timeout": 1800000,
      "contextWindow": 1048576,
      "maxOutputTokens": 65536,
      "supportsVision": false,
      "supportsThinking": true,
      "encrypted": false
    }
  ]
}
```

- `apiKey` pode começar em texto puro com `"encrypted": false`: na primeira
  subida do proxy o complemento criptografa com AES-256-GCM usando
  `.model-credentials-key` e troca o valor para `local-gcm:...`.
- Depois de editar o JSON, **reinicie o proxy** (passo 4.6) porque ele mantém
  a lista em memória.

#### 4.5.1 Modelos do catálogo atual (7 habilitados)

| `name` no `custom_models.json` | `externalModelName` | Provedor / endereço | Contexto / saída |
| --- | --- | --- | --- |
| `models/nvidia-nemotron` | `nvidia/nemotron-3-super-120b-a12b` | NVIDIA | padrão do complemento (1M / 32K) |
| `models/glm-5.3-flash` | `z-ai/glm-5.3-flash` | NVIDIA | 262.144 / 65.536 |
| `models/mistral-large-4` | `mistralai/mistral-large-4-1t-a52b` | NVIDIA | 262.144 / 65.536 |
| `models/nemotron-3-ultra` | `nvidia/nemotron-3-ultra-550b-a55b` | NVIDIA | 1.048.576 / 65.536 |
| `models/nemotron-3.5-lightning` | `nvidia/nemotron-3.5-lightning-30b-a3b` | NVIDIA | 1.048.576 / 262.144 |
| `models/minimax-m3.1-flash` | `minimaxai/minimax-m3.1-flash` | NVIDIA | 262.144 / 262.143 |
| `models/tokenrouter-deepseek-v4.1-flash-1214-free` | `deepseek/deepseek-v4.1-flash-1214-free` | TokenRouter | 1.048.576 / 65.536 |

> O `INSTALAR.ps1` desta pasta grava uma lista de **14 modelos** da instalação
> de 12/12 (incluindo 8 nomes do TokenRouter, 7 desabilitados por cota e o
> `models/tokenrouter-deepseek-v4.1-flash-1017-free`). Se quiser exatamente o
> catálogo atual de 7, use o JSON manual acima ou ajuste depois pelo gerenciador.
> O `INSTALAR.ps1` contém chaves embutidas — não compartilhe a pasta `abc`.

#### 4.5.2 Como inserir as chaves pelo gerenciador (alternativa recomendada)

```powershell
cd $HOME\antigravity-add-model
node scripts\desktop-service.mjs start --open
```

- Sobe o proxy e abre o **gerenciador de modelos** no navegador (link com
  código de uso único).
- No gerenciador você cria/edita cada modelo: `provider`, `apiFormat`,
  `apiUrl`, `externalModelName`, limites, chave (campo mascarado) e `enabled`.
- Salve e reinicie o serviço (`desktop-service.mjs stop` → `start`) para o
  proxy recarregar a lista.
- Sem `--open`, o `start` imprime uma `managementUrl` com token — **é segredo**;
  não compartilhe nem cole em logs.

### Passo 4.6 — Subir o proxy e validar

```powershell
cd $HOME\antigravity-add-model
node scripts\desktop-service.mjs start
node scripts\desktop-service.mjs status
node scripts\doctor.mjs --json
```

Resultados esperados:

- `status`: `{"status":"running","endpoint":"http://127.0.0.1:50999","port":50999,...}`
- `doctor`: `healthy: true`, build ok, modelos (7 habilitados, 0 inválidos),
  proxy ok.
- `gateway` aparece como `info` (serviço opcional; ignore).

Teste real do proxy (precisa ser **POST**):

```powershell
$r = Invoke-RestMethod -Uri "http://127.0.0.1:50999/v1internal:fetchAvailableModels" `
     -Method Post -Body '{}' -ContentType 'application/json'
$r.models.PSObject.Properties.Name
```

Deve listar os nomes `custom-...` (um por modelo habilitado).

> **Abrir `http://127.0.0.1:50999/v1internal` no navegador dá 404** — normal.
> O proxy só responde a POST nos endpoints RPC com sufixo de método
> (`/v1internal:loadCodeAssist`, `/v1internal:fetchAvailableModels` etc.).

Teste opcional de geração real (prova cota, não só autenticação):

```powershell
$chave = Read-Host 'Cole a chave do TokenRouter' -AsSecureString
$texto = [System.Net.NetworkCredential]::new('', $chave).Password
$body = @{ model = 'deepseek/deepseek-v4.1-flash-1214-free'
           messages = @(@{ role = 'user'; content = 'ping' })
           max_tokens = 5 } | ConvertTo-Json -Depth 5
Invoke-RestMethod -Uri 'https://api.tokenrouter.com/v1/chat/completions' `
  -Method Post -ContentType 'application/json' `
  -Headers @{ Authorization = "Bearer $texto" } -Body $body
```

### Passo 4.7 — Inicialização automática com o Windows

Sem isso, depois de reiniciar o computador o proxy fica parado e o IDE mostra
`failed to get load code assist response ... 127.0.0.1:50999 ... recusou
ativamente`.

Crie o arquivo

`%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\Antigravity_Proxy.vbs`

com o conteúdo:

```vbscript
' Antigravity local proxy (127.0.0.1:50999) - inicia oculto junto com o Windows
Option Explicit
Dim sh, perfil
Set sh = CreateObject("WScript.Shell")
perfil = sh.ExpandEnvironmentStrings("%USERPROFILE%")
sh.Run """C:\Program Files\nodejs\node.exe"" """ & perfil & "\antigravity-add-model\scripts\desktop-service.mjs"" start", 0, False
```

> Nos exemplos deste guia, `%USERPROFILE%` representa a pasta do usuário atual
> (ex.: `C:\Users\SeuUsuario`) e `%LOCALAPPDATA%`/`%APPDATA%` as pastas do
> perfil. Em scripts PowerShell use `$HOME`; nunca fixe o nome do usuário.
> O instalador `install\INSTALADOR.ps1` (recomendado) já gera o systray e a
> inicialização automática sem depender de caminhos fixos.

- Ajuste o caminho do `node.exe` e da pasta do complemento se forem outros.
- O `0` esconde a janela do console.
- Teste sem reiniciar o Windows:

```powershell
node $HOME\antigravity-add-model\scripts\desktop-service.mjs stop
wscript.exe //B //Nologo "$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Startup\Antigravity_Proxy.vbs"
Start-Sleep 4
node $HOME\antigravity-add-model\scripts\desktop-service.mjs status
# deve voltar a "running"
```

- Para desativar: apague o `Antigravity_Proxy.vbs` da pasta Startup.
- Alternativa de lançamento gerenciado (sem VBS): subir o proxy e depois abrir
  o IDE verificado:

```powershell
cd $HOME\antigravity-add-model
npm run ide:launch -- --resources "%LOCALAPPDATA%\Programs\Antigravity IDE\resources"
```

### Passo 4.8 — Abrir o Antigravity e testar

1. Abra o Antigravity IDE pelo atalho normal.
2. Faça o login Google normal, se pedido.
3. No seletor de modelo do chat, escolha um dos modelos `custom-*` (exibidos
   com o `displayName`).
4. Envie uma pergunta curta. A resposta em streaming confirma o caminho todo.
5. Se o modelo não aparecer: reinicie o proxy e feche/reabra o IDE (passo 8).

### Passo 4.9 — (Opcional) Python e fábrica de posts

Somente se você for usar o projeto `postagens` (gerador de posts):

1. Copie a pasta `%USERPROFILE%\Desktop\postagens` (inclui `Scripts\`,
   `controle\`, `Rascunho\`, `receitas_finais\`, etc.).
2. Instale o Python como no item 2.5 e confirme `python --version`.
3. No PowerShell, dentro de `%USERPROFILE%\Desktop\postagens`:

```powershell
python -X utf8 Scripts\gerar_post.py --ids <id>
python -X utf8 Scripts\validar_post_v96.py --ids <id>
```

4. A fábrica (`iniciar_fabrica.bat`) usa `pythonw` e o modelo
   `FABRICA_MODELO=tokenrouter/deepseek/deepseek-v4.1-flash-1017-free`
   (definido dentro do `.bat`), chamando `opencode run --agent
   redator-receitas --auto --format json -m %FABRICA_MODELO%`.
   - Iniciar: `iniciar_fabrica.bat` (roda `Scripts\fabrica_posts.py` oculto).
   - Status: `status_fabrica.bat`.
   - Parar: `parar_fabrica.bat` (cria `controle\PARAR_FABRICA`).
5. Auto-inicialização opcional da fábrica com o Windows (Registro):

```powershell
reg add "HKCU\Software\Microsoft\Windows\CurrentVersion\Run" /v "FabricaPosts" /t REG_SZ /d "%USERPROFILE%\Desktop\postagens\iniciar_fabrica.bat" /f
# remover:
reg delete "HKCU\Software\Microsoft\Windows\CurrentVersion\Run" /v "FabricaPosts" /f
```

---

## 5. Configurações adicionais

### 5.1 Variáveis de ambiente (Windows)

- Local: Registro `HKCU\Environment` (variáveis do usuário).
- Gravar: `setx NOME "valor"` e abrir um terminal novo.
- Ver nomes (sem valores): `Get-ChildItem Env: | Select-Object Name`.
- Usadas nesta máquina: `NVIDIA_API_KEY` (e `_2`, `_3`, `_4`),
  `TOKENROUTER_API_KEY`, `EXA_API_KEY`, `TAVILY_API_KEY`, `GOOGLE_API_KEY`.

### 5.2 OpenCode (fora do Antigravity)

`%USERPROFILE%\.config\opencode\opencode.jsonc` configura o OpenCode, que é
outro cliente (usado pela fábrica de posts):

- provedor `nvidia`: `apiKey: "{env:NVIDIA_API_KEY}"`, com rotação em
  `"env": ["NVIDIA_API_KEY","NVIDIA_API_KEY_2","NVIDIA_API_KEY_3","NVIDIA_API_KEY_4"]`,
  base `https://integrate.api.nvidia.com/v1`.
- provedor `tokenrouter`: `apiKey: "{env:TOKENROUTER_API_KEY}"`,
  base `https://api.tokenrouter.com/v1`, modelo
  `deepseek/deepseek-v4.1-flash-1017-free`.
- **Atenção de segurança:** esse arquivo tem chaves em texto puro em alguns
  blocos MCP (ex.: `nvidia-nim-mcp`) e em comentários. Não copie o arquivo para
  lugar público; prefira `{env:...}` e rotacione as chaves expostas.

### 5.3 Portas e opções

- Padrão do proxy: `50999`. Alternativa: `--port 51001` em
  `ide.mjs apply` e `desktop-service.mjs start` (reavalie o ajuste).
- Gateway opcional do complemento (não é necessário para o IDE): aparece como
  `info: Not reachable` no doctor.
- Os scripts do complemento também aceitam `--data-dir <pasta>` para outro
  diretório de dados de modelos.

### 5.4 Identidades nativas (`custom_model_identities.json`)

Gerado automaticamente pelo proxy; **não edite se puder evitar**.

- `version: 1`; `assignments`: nome do modelo → índice inteiro **0 a 650**
  (capacidade 651; vira `MODEL_PLACEHOLDER_M<índice>`);
  `reserved`: índices ocupados por modelos nativos do Google; sem duplicatas.
- Sempre UTF-8 **sem BOM**.
- Erros e correção: ver seção 8 (`Invalid native model identity allocation`,
  `Native model identity lock remains`).

---

## 6. Verificação final

| # | O que verificar | Comando | Esperado |
| --- | --- | --- | --- |
| 1 | Node e Git | `node -v`, `git --version` | v22.13+ / qualquer |
| 2 | Complemento compilado | `Test-Path %USERPROFILE%\antigravity-add-model\dist\standaloneService.js` | `True` |
| 3 | Ajuste do IDE | `node scripts\ide.mjs status` | `applied: true`, `status: configured` |
| 4 | Proxy rodando | `node scripts\desktop-service.mjs status` | `running` em `127.0.0.1:50999` |
| 5 | Saúde | `node scripts\doctor.mjs --json` | `healthy: true`, modelos habilitados, 0 inválidos |
| 6 | Modelos no proxy | `POST /v1internal:fetchAvailableModels` | 200 + nomes `custom-*` |
| 7 | Auto-inicialização | `Test-Path "$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Startup\Antigravity_Proxy.vbs"` | `True` |
| 8 | IDE usa o proxy | `Get-Content "$env:APPDATA\Antigravity IDE\User\settings.json"` | `"jetski.cloudCodeUrl": "http://127.0.0.1:50999"` |
| 9 | Teste no IDE | abrir IDE, escolher modelo, enviar prompt | resposta em streaming |
| 10 | Python (opcional) | `python --version` | 3.11+ |

---

## 7. Rotina depois de reiniciar o Windows

1. Faça login; aguarde alguns segundos (o VBS sobe o proxy oculto).
2. Se quiser, confirme: `node $HOME\antigravity-add-model\scripts\desktop-service.mjs status`.
3. Abra o Antigravity IDE e use normalmente.
4. Se o IDE já estava aberto antes do proxy subir, feche e reabra.

Se o erro `loadCodeAssist ... 127.0.0.1:50999 ... recusou ativamente` aparecer,
rode `desktop-service.mjs start` e reabra o IDE.

---

## 8. Solução de problemas

| Sintoma | Causa | Correção |
| --- | --- | --- |
| `failed to get load code assist response: Post "http://127.0.0.1:50999/v1internal:loadCodeAssist": dial tcp 127.0.0.1:50999: connectex: ... recusou ativamente` | proxy parado | `cd $HOME\antigravity-add-model; node scripts\desktop-service.mjs start`; verifique o VBS da pasta Startup (passo 4.7); reabra o IDE |
| `GET http://127.0.0.1:50999/v1internal` → 404 | rota não existe para GET | é esperado; teste com POST em `/v1internal:fetchAvailableModels` |
| Modelos somem do seletor; log: `Invalid native model identity allocation` | `custom_model_identities.json` com índice fora de 0–650 ou duplicado | pare proxy, faça backup, corrija o índice (ou remova a linha do modelo) e salve em UTF-8 **sem BOM**; valide com o módulo `dist/modelIdentity.js`; veja 8.1 |
| `Native model identity lock remains...` | processo encerrado no meio da alocação | feche IDE/proxy; apague só `custom_model_identities.lock`; preserve o `.json`; reinicie |
| `Unexpected token '﻿'` / JSON inválido | arquivo com BOM | salve em UTF-8 sem BOM |
| Modelo novo não aparece | proxy guarda a lista em memória | reinicie o proxy (`stop` → `start`) e reabra o IDE |
| `DECRYPTION_FAILED` | `.model-credentials-key` apagada ou de outra máquina | reabra o gerenciador e digite a chave de novo |
| `Unsupported provider: tokenrouter` | `provider` fora da lista | use `"provider": "custom"` |
| `maxOutputTokens must be smaller than contextWindow` | saída ≥ contexto | reduza `maxOutputTokens` |
| HTTP 403 no provedor | sem cota/saldo na conta | recarregue no provedor ou desabilite o modelo |
| `ide.mjs check` recusa a versão do IDE | versão não reconhecida | não force; atualize o complemento (`git pull`, `npm ci --ignore-scripts`, `npm run build`) ou aguarde suporte |
| IDE ignorou o ajuste após atualizar | update apagou o ajuste | com o IDE fechado: `node scripts\ide.mjs apply` |
| Porta 50999 ocupada | outro processo/serviço | pare o serviço antigo (`desktop-service.mjs stop`) ou use `--port 51001` |
| `doctor` mostra `gateway: Not reachable` | gateway opcional desligado | ignore; não afeta o IDE |

### 8.1 Corrigir identidades nativas (procedimento seguro)

```powershell
cd $HOME\antigravity-add-model
node scripts\desktop-service.mjs stop
Copy-Item "$HOME\.gemini\antigravity\custom_model_identities.json" "$HOME\.gemini\antigravity\custom_model_identities.json.bak-$(Get-Date -Format yyyyMMdd-HHmmss)"
```

1. Edite `%USERPROFILE%\.gemini\antigravity\custom_model_identities.json`:
   corrija o índice inválido (0–650, sem duplicar com `reserved` ou com outro
   modelo) **ou** remova a linha do modelo — o proxy realoca no próximo pedido.
2. Salve em UTF-8 sem BOM.
3. Valide:

```powershell
node -e "const {allocateModelIdentities}=require('./dist/modelIdentity.js'); const fs=require('fs'); const models=JSON.parse(fs.readFileSync('%USERPROFILE%/.gemini/antigravity/custom_models.json','utf8')).models; console.log(JSON.stringify(allocateModelIdentities('%USERPROFILE%/.gemini/antigravity', models, []), null, 2))"
```

Se não der erro e listar `placeholderId` para todos, está ok.
4. `node scripts\desktop-service.mjs start` e teste `fetchAvailableModels`.
5. Feche/reabra o IDE.

### 8.2 Reaplicar/atualizar o complemento

```powershell
cd $HOME\antigravity-add-model
git pull
npm ci --ignore-scripts
npm run build
# com o IDE fechado:
node scripts\ide.mjs check
node scripts\ide.mjs apply
node scripts\desktop-service.mjs start
```

Antes de atualizar o IDE: `node scripts\update-preflight.mjs check --resources
"%LOCALAPPDATA%\Programs\Antigravity IDE\resources"` e `prepare`;
depois, reaplique com `ide.mjs apply`.

---

## 9. Segurança, manutenção e reversão

### 9.1 Segurança

- O proxy escuta **só em loopback** (`127.0.0.1:50999`). Não exponha a porta em
  firewall/roteador.
- Nunca compartilhe `custom_models.json`, `.model-credentials-key` ou a pasta
  `%USERPROFILE%\Desktop\abc` (o `INSTALAR.ps1` tem chaves embutidas).
- Se uma chave aparecer em arquivo público/script, **rotacione no provedor**
  (apagar o arquivo não invalida a chave).
- Guarde `.model-credentials-key` em backup privado: sem ela os valores
  `local-gcm:` não abrem.
- Aviso de termos: o Antigravity proíbe contornar o runtime/transformar o IDE
  em proxy de modelos (item 6 dos termos oficiais). A rota alternativa de menor
  risco é usar o complemento apenas como MCP, sem ajustar o IDE.

### 9.2 Reverter tudo

```powershell
# 1) IDE fechado: devolve settings.json original
cd $HOME\antigravity-add-model
node scripts\ide.mjs restore
node scripts\ide.mjs status

# 2) para o proxy e remove o autostart
node scripts\desktop-service.mjs stop
Remove-Item "$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Startup\Antigravity_Proxy.vbs" -Force

# 3) (opcional) remove as entradas gerenciadas de modelos
powershell -ExecutionPolicy Bypass -File "%USERPROFILE%\Desktop\abc\INSTALAR.ps1" -Remover -SkipService
```

Para restaurar um backup de modelos: pare o proxy, copie o `.bak` sobre
`custom_models.json` (sem BOM), suba o proxy.

### 9.3 Onde ficam os backups

| Arquivo | Conteúdo |
| --- | --- |
| `custom_model_identities.json.bak-20261219-invalido700` | versão inválida (índice 700) substituída em 19/12 |
| `custom_model_identities.json.bak-20261219-tokenrouter` | versão anterior ao modelo TokenRouter atual (14 assignments) |
| `custom_models.json.bak-20261219-tokenrouter` | modelos antes do TokenRouter atual |
| `custom_models.json.bak-*` | cópias datadas de cada edição anterior |

---

## 10. Registro da máquina atual (19/12/2026)

### 10.1 O que foi corrigido nesta data

1. **Proxy parado** → iniciado em `127.0.0.1:50999`.
2. **Auto-inicialização criada**: `Antigravity_Proxy.vbs` na pasta Startup
   (testada: parar → VBS → voltar a rodar).
3. **Identidades nativas corrigidas**: em `custom_model_identities.json`,
   `"models/tokenrouter-deepseek-v4.1-flash-1214-free": 700` → `317`
   (índice livre calculado pelo algoritmo; backup do arquivo inválido feito;
   gravado em UTF-8 sem BOM; validado pelo módulo `dist/modelIdentity.js` e por
   `POST /v1internal:fetchAvailableModels`, HTTP 200 com 7 modelos).
4. **Nenhuma configuração do Antigravity foi removida**: `settings.json`
   mantém `jetski.cloudCodeUrl`, `ide.mjs status` retorna `applied: true`,
   `custom_models.json` tem 7 modelos habilitados.
5. **Registro `FabricaPosts`** criado em
   `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` apontando para
   `%USERPROFILE%\Desktop\postagens\iniciar_fabrica.bat` (opcional; remover com
   `reg delete ... /v FabricaPosts /f`).

### 10.2 Estado verificado

```json
// node scripts/doctor.mjs --json (resumo)
{ "healthy": true,
  "checks": [
    { "name": "build",  "status": "ok", "message": "All required addon modules are present" },
    { "name": "models", "status": "ok", "message": "7 models, 7 enabled, 0 invalid" },
    { "name": "proxy",  "status": "ok", "message": "Health endpoint responded" }
  ] }
```

- `ide.mjs status`: `applied: true`, `status: configured`, endpoint
  `http://127.0.0.1:50999`.
- `desktop-service.mjs status`: `running` em `http://127.0.0.1:50999`.
- Identidades atribuídas: `M64`, `M442`, `M507`, `M540`, `M521`, `M500`,
  `M317`.

### 10.3 Ambiente desta máquina

- Python padrão do PATH: **3.15.2** (`%LOCALAPPDATA%\Python\pythoncore-3.15-64\python.exe`);
  também 3.11.9 (com `fitz`, `pypdf`, `pytesseract`) e 3.8.10 (legado).
- Node **24.11.0**, npm **11.6.1**, Git **2.55.0**.
- Tesseract-OCR em `C:\Program Files\Tesseract-OCR\tesseract.exe`.
- Antigravity IDE **2.10.0** em
  `%LOCALAPPDATA%\Programs\Antigravity IDE\Antigravity IDE.exe`.

---

## 11. Referências

- `README.md` (nesta pasta) — instalação original de 12/12/2026 e o
  `INSTALAR.ps1`.
- `KIMI-NVIDIA.md` e `KIMI-TOKENROUTER.md` — configuração do Kimi Code.
- Artigo: https://www.canalqb.com.br/2026/12/antigravity-com-nvidia-veja-antes-de.html
- Complemento: https://github.com/vahapogut/antigravity-add-model
- Documentação interna do complemento:
  `%USERPROFILE%\antigravity-add-model\docs\ide.md`,
  `docs\configuration.md`, `docs\compatibility.md`.
