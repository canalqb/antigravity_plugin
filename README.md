# Antigravity plugin canalqb

**Gerenciador de provedores, modelos, tokens e systray para o Antigravity IDE — CanalQb.**

> Versão **1.2.1** (fonte única: [`VERSION`](VERSION)) · Windows 10/11 · Publicado por **CanalQb** · https://canalqb.com.br
>
> *Feito com Master Rules Claude v9.6*

---

## Visão geral

O **Antigravity plugin canalqb** instala, configura e mantém o caminho entre o **Antigravity IDE** e os provedores de modelos (NVIDIA NIM, TokenRouter, OpenRouter, Hugging Face, Ollama local e fornecedores Custom). Ele reúne, em um único aplicativo com ícone na área de notificação (systray):

- proxy local em `http://127.0.0.1:50999` (porta editável) fornecido pelo complemento `antigravity-add-model`;
- cadastro seguro de tokens por fornecedor (DPAPI), com vários tokens e prioridade;
- catálogo pesquisável de modelos, com filtros, editor simples/avançado e teste real de inferência;
- **Meu modelo preferido** por finalidade, com alternativos de contingência e failover;
- atualização automática de catálogos na inicialização, com carência de 2 sincronizações antes de retirar um modelo;
- notificações do Windows e central de notificações quando um token exige ação;
- assistente de sondagem para NVIDIA NIM local (sem downloads sem confirmação);
- autoinstalador por usuário, sem administrador, com atalhos, desinstalador e início com o Windows.

```text
Antigravity IDE  ──►  http://127.0.0.1:50999 (proxy local)
                           │
         Antigravity plugin canalqb (systray + UI 127.0.0.1:50998)
           ├─ provedores, modelos, tokens (DPAPI), preferências
           ├─ gera custom_models.json (chaves local-gcm) para o complemento
           └─ NVIDIA NIM · TokenRouter · OpenRouter · Hugging Face · Ollama · Custom
```

---

## Notas de atualização

### Não lançado (em desenvolvimento, após 1.2.1)

- **Atualização automática em segundo plano na bandeja**: a systray verifica o GitHub ~20 s após iniciar e a cada 30 minutos (ajustável por `ANTIGRAVITY_UPDATE_INTERVAL_MINUTES`, mínimo 5) em um processo Python oculto, sem janela modal e sem interromper o uso. Ao aplicar, mostra um único balão por versão (*Atualizacao pronta...*) e o item **Reiniciar para atualizar** no menu; o reinício (serviço, servidor da interface e bandeja) só acontece quando o usuário clica no item ou no balão. Falhas em segundo plano vão apenas para `tray.log`. O atualizador ganhou travas de execução e cópia, manifesto de arquivos instalados (limpeza de obsoletos) e `pending_restart` em `update_state.json`; novos comandos `update --state`, `--clear-pending` e `--mark-notified <commit>`.
- **Regra da lista do Antigravity**: modelos de fornecedores com `auth_type` diferente de `none` que não tenham token ativo/decifrável deixam de ser listados como disponíveis (aparecem em "Sem token — fora da lista", apenas informativos), não são gravados no `custom_models.json` do complemento, são ignorados na leitura do arquivo e não são executados pelo gateway (`sem_token`). Fornecedores sem autenticação (`auth_type = none`) continuam funcionando normalmente.
- **Portabilidade fora do Windows**: `security.py` não importa mais `ctypes.wintypes` no nível do módulo e protege segredos fora do Windows com chave local `secret.key` (permissão 0600, fluxo SHA-256 + HMAC-SHA256, prefixo `lkey:v1:`); valores legados `b64:` continuam legíveis. `startup.py` e `proxy_manager.start_tray()` viram no-op fora do Windows e `paths.py` usa `XDG_DATA_HOME`/`~/.local/share` em vez de `~/AppData/Local`.

### Versão 1.2.1 — 27/12/2026

- **Correção da Central de notificações**: abrir o detalhe de uma notificação voltou a funcionar (`TypeError: ico is not a function` em `explainNotif`), com o botão **Revalidar token** exibindo o ícone correto; o mesmo ajuste preventivo foi aplicado ao diálogo de confirmação.

### Versão 1.2.0 — 27/12/2026

- **Systray abre o site oficial**: clique esquerdo, segunda instância e "Abrir Provedores e Modelos" abrem `https://antigravity.canalqb.com.br/` (com `?api_port=<porta>`), e não mais `http://127.0.0.1:50998/`.
- **Notificações do Windows com nome próprio**: AUMID `CanalQb.AntigravityPlugin` e nome de exibição **Antigravity CanalQb** no lugar de "Windows PowerShell 5.1", com ícone do tray e toast nativo do Windows (fallback para balão).
- **Central de notificações**: novo botão **Revalidar todas** (`POST /api/notifications/revalidate-all`) que revalida os tokens pendentes e **exclui imediatamente** cada notificação resolvida, sem esperar 1 hora.

### Versão 1.1.0 — 27/12/2026

- **Lista de MCPs** (`GET /api/mcps`): catálogo com 10.000 itens de 5 fontes, busca por nome/descrição, filtros de Cliente/Servidor e fonte, paginação de 50 itens e cards com explicação simples e link.
- **Sistema de Relatórios** em Configurações: OTP de 8 dígitos por e-mail, sessão segura com CSRF, envio SMTP Gmail 587 STARTTLS e configuração SMTP local protegida por DPAPI (comando `smtp`).
- **Integração com OpenCode**: correção preservando comentários do `opencode.jsonc`, provedor `antigravity-canalqb` apontando para `http://127.0.0.1:50998/v1`, filtro de modelos não-chat, ordenação alfabética idempotente e variantes `--thinking-disabled` para modelos com reasoning.
- **Instalador mais seguro**: pergunta quais agentes detectados usar, encerra processos do plugin antes de copiar e evita a pasta aninhada `src\src\antigravity_plugin`.
- **Verificação periódica automática** de fornecedores (`auto-sync`, padrão de 360 minutos), com remoção reversível de modelos indisponíveis.
- **Documentação**: guia de portabilidade Linux em [`docs/PORTABILIDADE_LINUX.md`](docs/PORTABILIDADE_LINUX.md) e critérios de validação em [`PENDENCIAS.md`](PENDENCIAS.md).

O histórico completo fica em [`CHANGELOG.md`](CHANGELOG.md). A cada nova versão, o número em [`VERSION`](VERSION) é atualizado e as notas são publicadas aqui, no changelog e em [GitHub Releases](https://github.com/canalqb/antigravity_plugin/releases) com o título `Antigravity plugin canalqb vX.Y.Z`.

---

## Integração Google na página pública (somente site)

A página **https://antigravity.canalqb.com.br/** é preparada para os serviços Google diretamente nos arquivos estáticos do site — **o plugin local não pede OAuth, não exibe painel Google e não armazena credenciais Google**:

- **Google AdSense**: `<meta name="google-adsense-account">`, script `adsbygoogle.js` (uma única vez), `site/ads.txt` e configuração em `site/google-config.js`.
- **Google Analytics 4 / Google Tag**: Measurement ID em `site/google-config.js`; o script `site/google-integration.js` carrega `gtag.js` e rastreia páginas, cliques e formulários.
- **Google Tag Manager**: suporte a `GTM_CONTAINER_ID` em `site/google-config.js` (quando publicado).
- **Consent Mode V2**: banner de cookies com aceitar todos, recusar opcionais e personalizar; padrão `denied`; preferência gravada no navegador.
- **Search Console / SEO**: `site/sitemap.xml`, `site/robots.txt`, URLs canônicas, Open Graph e estrutura semântica; meta de verificação suportada em `site/google-integration.js`.
- **Maps e reCAPTCHA**: carregamento opcional via chaves públicas em `site/google-config.js`.
- **Páginas de compliance no rodapé**: Sobre, Privacidade, Cookies, Termos e Contato (abrem em modal; apenas `canalqb.com.br` abre em nova aba).
- **Segurança**: `site/google-config.js` contém somente identificadores públicos; nenhum secret/token/refresh token é publicado no site ou no repositório. Credenciais privadas usadas para configurar os serviços ficam apenas no cofre local do mantenedor.

Para alterar a configuração pública, edite `site/google-config.js` (ou `google_public.json` na raiz, opcional) e rode `python scripts\build_site.py`; publique a pasta `site/` no Cloudflare Pages (ou use `scripts\deploy_cloudflare.ps1`).

## Página na web (Cloudflare Pages)

- Site: **https://antigravity.canalqb.com.br/** (origem: pasta [`site/`](site/), publicada pelo Cloudflare Pages a partir do GitHub `canalqb/antigravity_plugin`).
- A página é a mesma interface do plugin. Se o plugin **não estiver instalado/rodando** no computador, ela mostra a tela de instalação passo a passo no PowerShell, com o link do `INSTALADOR.ps1` e o comando de download/execução.
- Com o plugin instalado, o systray abre esta página e a interface se comunica com a API local em `http://127.0.0.1:50998` (CORS restrito a `https://antigravity.canalqb.com.br` e `http://antigravity.canalqb.com.br`).
- Para atualizar o site: edite `src/antigravity_plugin/ui.html`, rode `python scripts\build_site.py` e faça commit da pasta `site/`; o Cloudflare Pages publica automaticamente. O deploy manual pode ser feito com `scripts\deploy_cloudflare.ps1` (variáveis `CLOUDFLARE_API_TOKEN` e `CLOUDFLARE_ACCOUNT_ID`).
- O `INSTALADOR.ps1` é autossuficiente: se executado sozinho (baixado pelo link), ele baixa o repositório `.zip` no GitHub e continua a instalação.

## Requisitos

| Requisito | Versão / observação |
| --- | --- |
| Windows | 10 ou 11, 64 bits, PowerShell 5.1+ |
| Node.js | **22.13+** (testado: v24.11.0) — o proxy é Node.js |
| Git | Para clonar o complemento quando necessário (testado: 2.55.0) |
| Python | **3.10+** (testado: 3.15.2) — núcleo do plugin usa somente a biblioteca padrão |
| Antigravity IDE | Versão testada: 2.10.0 — https://antigravity.google/download |
| Ollama (opcional) | `http://localhost:11434` para modelos locais/offline |
| NVIDIA NIM local (opcional) | Exige GPU NVIDIA, Docker Desktop, WSL2 e RAM — o assistente verifica antes |

O instalador tenta instalar Node.js, Git e Python via `winget` quando faltarem e mostra o link oficial caso não seja possível.

---

## Instalação

### Autoinstalador (recomendado)

Feche o Antigravity IDE e execute no PowerShell, a partir da pasta do projeto:

```powershell
powershell -ExecutionPolicy Bypass -File .\install\INSTALADOR.ps1
```

Instalação silenciosa com porta personalizada (aceita também `/SILENT` e `/PORT=NNNNN`):

```powershell
powershell -ExecutionPolicy Bypass -File .\install\INSTALADOR.ps1 -Silent -Port 50999
```

Opções úteis do instalador:

| Parâmetro | Efeito |
| --- | --- |
| `-Port 50999` | porta de acesso do proxy (padrão 50999) |
| `-Silent` | sem interação; também aceita `/SILENT` |
| `-DesktopShortcut` | cria atalho na Área de Trabalho |
| `-NoDeps` | não instala pre-requisitos via winget (apenas valida) |
| `-NoLaunch` | não inicia systray/serviço ao final |
| `-InstallDir <pasta>` | pasta de instalação (padrão `%LOCALAPPDATA%\Programs\antigravity-plugin-canalqb`) |
| `-DataDir <pasta>` | pasta de dados (padrão `%LOCALAPPDATA%\antigravity-plugin-canalqb`) |
| `-AddonPath <pasta>` | caminho do complemento `antigravity-add-model` |
| `-AddonDataDir <pasta>` | dados do complemento (padrão `%USERPROFILE%\.gemini\antigravity`) |
| `-Repair` | reinstala arquivos preservando dados |
| `-Uninstall` | desinstala (mantém dados por padrão) |
| `-Uninstall -RemoveData` | desinstala e apaga os dados do usuário |

O instalador executa 9 etapas: pré-requisitos → complemento → parada de instâncias → ajuste do IDE → cópia dos arquivos → inicialização/migração → início com Windows/atalhos/desinstalador → início do plugin → validação final.

### Instalação manual (para entender ou reparar)

```powershell
# 1) Complemento (se ainda não existir em %USERPROFILE%\antigravity-add-model)
cd $HOME
git clone https://github.com/vahapogut/antigravity-add-model.git
cd antigravity-add-model
npm ci --ignore-scripts
npm run build

# 2) Ajuste do IDE (IDE FECHADO)
node scripts\ide.mjs check
node scripts\ide.mjs apply --port 50999
node scripts\ide.mjs status

# 3) Inicializar o plugin (migra custom_models.json e tokens de ambiente)
cd $HOME\Desktop\abc
$env:PYTHONPATH = "$PWD\src"
python -m antigravity_plugin init --port 50999 --json

# 4) Subir o proxy e a interface local
python -m antigravity_plugin service start
python -m antigravity_plugin ensure-server --open
```

---

## Systray e interface

O ícone **Antigravity plugin canalqb** usa `assets/tray.ico` (16, 20, 24, 32, 48, 64 e 256 px). O tooltip mostra produto, versão, porta e estado. Clique **esquerdo** abre a interface; clique **direito** abre o menu:

1. `Antigravity plugin canalqb v1.2.1` (cabeçalho)
2. `Estado: Em execução na porta 50999` (atualizado ao vivo)
3. `Abrir Provedores e Modelos`
4. `Configurações…` / `Alterar porta de acesso…` (diálogo com validação e reversão)
5. `Atualizar catálogos agora`
6. `Atualizar sistema agora (GitHub)` — mesma atualização silenciosa em segundo plano, com balões de início/resultado por ser ação manual
7. `Reiniciar para atualizar (<commit curto>)` — visível apenas quando há atualização aplicada aguardando reinício
8. `Central de notificações`
9. `Serviço` → Iniciar / Parar / Reiniciar
10. `Iniciar com o Windows` (marca de seleção)
11. `Abrir pasta de logs`
12. `Sobre / Versão`
13. `Sair`

A interface local fica em **http://127.0.0.1:50998/** (somente localhost) com as abas **Visão geral**, **Fornecedores**, **Modelos**, **Modelos no Antigravity**, **Agentes de IA**, **Lista de MCPs**, **Notificações** e **Configurações**.

> **Porta de acesso:** padrão **50999**, editável em Configurações ou no menu da systray. Aceita inteiros de 1024 a 65535, exceto 11434 (Ollama) e 50998 (interface). A porta é testada antes de salvar; se a abertura falhar, o plugin reverte para a anterior. Precedência: linha de comando > variável de ambiente > configuração salva > 50999.

---

## Provedores, tokens e modelos

- **Fornecedores integrados:** mais de 40 fornecedores já cadastrados (NVIDIA NIM, TokenRouter, OpenRouter, Hugging Face, Ollama local, GroqCloud, Google AI Studio, Cloudflare Workers AI, Mistral, SambaNova, Cohere, Cerebras, GitHub Models, SiliconFlow, Together AI, Replicate, Chutes, AI21, OVHcloud, Vercel AI Gateway, Z.AI, Aion Labs, LLM7, AI/ML API, DeepInfra, Fireworks AI, Novita AI, Lepton AI, Hyperbolic, FriendliAI, Nebius, Infermatic, Kilo, Requesty, Portkey, LiteLLM, Hetzner, Anthropic, OpenAI, DeepSeek, xAI, TryFlama). Cada fornecedor traz o link **Obter token** (onde criar a chave) e pode ser editado (URL base, endpoint de modelos, autenticação, link do token). Também é possível criar fornecedores **Custom**.
- **Adicionar modelo customizado:** botão **+ Adicionar modelo customizado** nas abas Modelos e Visão geral, com dica passo a passo (escolher fornecedor, identificador exato, nome, contexto, saída e capacidades).
- **Listas e tabelas:** exibem 5 linhas por vez com barra de rolagem e campo de pesquisa que filtra qualquer palavra de qualquer coluna conforme o usuário digita (Fornecedores, Modelos, Preferências e Notificações).
- **Tokens por fornecedor:** o token cadastrado alimenta automaticamente todos os modelos daquele fornecedor. É possível ter vários tokens com prioridade; quando um atinge limite temporário/cota, o próximo é acionado e uma notificação é criada com provedor e máscara (`...A82F`).
- **Segurança:** tokens protegidos com Windows **DPAPI** no `plugin.db` (fora do Windows, chave local `secret.key` com permissão 0600 e autenticação HMAC-SHA256, prefixo `lkey:v1:`); nunca aparecem completos na interface, logs ou notificações. A exportação de diagnóstico omite credenciais.
- **Edição de modelo:** modo Simples e Avançado com `invoke_url`, `stream`, `payload`, `model`, `state`, `headers`, `timeout`, `connect_timeout`, `read_timeout`, `token_limits`, `advanced_parameters`, QR e restauração do padrão (diff preserva o template do fornecedor).
- **Sincronização de catálogos:** na inicialização, ao abrir a interface e pelo botão "Atualizar agora". Modelos novos entram; metadados são atualizados; ausentes só saem do catálogo ativo após **2 sincronizações consecutivas bem-sucedidas** (carência) e nunca por falha de rede/timeout. Queda brusca (>50%) é tratada como suspeita e não remove modelos. Histórico e configurações são preservados.
- **Meu modelo preferido:** por finalidade (`general`, `programming`, `research`, `analysis`, `image`, `video`, `writing`, `reasoning`), com modelo principal, alternativos sem limite, política de credencial, failover automático e permissão de fallback entre fornecedores.

### Onde ficam

| Item | Caminho |
| --- | --- |
| Instalação | `%LOCALAPPDATA%\Programs\antigravity-plugin-canalqb` |
| Dados (banco, logs, backup) | `%LOCALAPPDATA%\antigravity-plugin-canalqb` |
| Configurações do IDE | `%APPDATA%\Antigravity IDE\User\settings.json` |
| Modelos do proxy | `%USERPROFILE%\.gemini\antigravity\custom_models.json` |
| Complemento | `%USERPROFILE%\antigravity-add-model` ou `<install>\addon` |
| Guia detalhado do zero (genérico para qualquer usuário) | [`DOCUMENTACAO_COMPLETA.md`](DOCUMENTACAO_COMPLETA.md) |
| Guia do usuário final | [`LEIA-ME.txt`](LEIA-ME.txt) |
| Especificação do produto | `nao_enviar_para_github/implementacao.txt` (pasta local ignorada pelo Git — contém tokens e chaves) |

---

## CLI

```powershell
$env:PYTHONPATH = "$HOME\Desktop\abc\src"
python -m antigravity_plugin status --json
python -m antigravity_plugin service start
python -m antigravity_plugin service stop
python -m antigravity_plugin service restart
python -m antigravity_plugin set-port 51001 --json
python -m antigravity_plugin sync --json
python -m antigravity_plugin notifications --unread --json
python -m antigravity_plugin startup on
python -m antigravity_plugin probe --json
python -m antigravity_plugin ensure-server --open
python -m antigravity_plugin validate <credential_id>
```

---

## Modelos testados (evidência real)

### Nuvem

| Item | Resultado | Observação |
| --- | --- | --- |
| Proxy local `POST /v1internal:fetchAvailableModels` | HTTP 200 com 7 modelos (6 NVIDIA + 1 TokenRouter) | verificado em 19/12/2026 na máquina de referência |
| Teste de inferência por modelo | **não testado** até clicar em "Testar" na aba Modelos | "listado no catálogo" ≠ "testado" |

### PC local (execução local)

| Item | Resultado | Observação |
| --- | --- | --- |
| Hardware de referência | Intel Core i5-13420H, 16 GB RAM, sem GPU dedicada | NVIDIA NIM local **incompatível** (assistente mostra o motivo) |
| Ollama | instalado em `http://localhost:11434`; modelos dependem do que estiver baixado | marcar como testado somente após chamada real |

---

## Testes

```powershell
cd $HOME\Desktop\abc
$env:PYTHONPATH = "$PWD\src"
python -m unittest discover -s tests -v
```

Cobertura desta versão: banco e seed de provedores, DPAPI e mascaramento, CRUD de credenciais/modelos/configurações, classificação de erros, sincronização com carência, preferências e API HTTP local (ver `tests/test_plugin.py`).

---

## Segurança e manutenção

- Nunca compartilhe `%LOCALAPPDATA%\antigravity-plugin-canalqb` nem `.model-credentials-key` do complemento.
- Se uma chave vazar, rotacione no provedor — apagar o arquivo não invalida a chave.
- O proxy e a interface escutam somente em `127.0.0.1`; não exponha as portas 50999/50998 na rede.
- Requisito legal dos provedores: respeite os termos de uso (o complemento altera o endpoint do Antigravity IDE; há risco contratual descrito no artigo de referência).
- Backups: o plugin mantém `backup\` antes de atualizações/migrações e o complemento mantém `custom_models.json.bak-*`.

---

## Desinstalação

```powershell
powershell -ExecutionPolicy Bypass -File "$env:LOCALAPPDATA\Programs\antigravity-plugin-canalqb\install\INSTALADOR.ps1" -Uninstall
```

Por padrão os dados do usuário são mantidos. Para apagar também `%LOCALAPPDATA%\antigravity-plugin-canalqb`, acrescente `-RemoveData`.

---

## Estrutura do repositório

```text
abc/
├── VERSION, CHANGELOG.md, README.md, LEIA-ME.txt
├── .gitignore
├── assets/tray.ico, assets/tray_preview.png
├── install/INSTALADOR.ps1
├── src/antigravity_plugin/ (nucleo Python + ui.html)
├── tray/antigravity_tray.ps1, tray/update_helpers.ps1, tray/restart_for_update.ps1, tray/launch_tray.vbs
├── tests/test_plugin.py
├── docs/ (documentacao de apoio)
├── DOCUMENTACAO_COMPLETA.md
└── INSTALAR_DO_ZERO.ps1 (instalador legado do complemento)
```

---

## Links

- Site: https://canalqb.com.br
- Repositório: https://github.com/canalqb/antigravity_plugin
- Complemento: https://github.com/vahapogut/antigravity-add-model
- Artigo de referência: https://www.canalqb.com.br/2026/12/antigravity-com-nvidia-veja-antes-de.html

*Feito com Master Rules Claude v9.6*
