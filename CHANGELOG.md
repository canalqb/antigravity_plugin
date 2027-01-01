# Changelog — Antigravity plugin canalqb

Todas as mudanças relevantes do projeto são registradas aqui.
Formato baseado em Keep a Changelog; versão em `VERSION` (fonte única).

## [Não lançado] - 03/01/2027

### Adicionado
- **Motor de direcionamento e migração de tokens baseado no fornecedor** (`src/antigravity_plugin/token_router.py`, tabela `token_migrations` em `db.py`): perfis dedicados por fornecedor (OpenRouter, Groq, Anthropic, Google AI Studio, NVIDIA NIM, TokenRouter, OpenAI, Hugging Face, Cloudflare, GitHub Models, Cerebras, SambaNova, Mistral, DeepSeek, xAI, Vercel, Cohere, gateways e customizados) com cálculo preciso de expiração/cooldown a partir de cabeçalhos HTTP (`Retry-After`, `X-RateLimit-Reset` em epoch s/ms, `x-ratelimit-reset-requests/tokens` em duração Go, `anthropic-ratelimit-*-reset` ISO-8601), dicas no corpo de erro (ex.: Gemini `"Please retry in Xs"`), janelas de reset (`00:00 UTC`, horária, recarga manual) e quarentena automática para chaves expiradas (`401`/`402`/`403` sem saldo); migração imediata em HTTP 429 quando há token reserva elegível (sem desperdiçar retentativas), recuperação automática ao vencer `reset_at`, persistência de `last_used_at` e histórico de migrações no SQLite e no Monitoramento; novas rotas `GET /api/token-router`, `GET /api/token-router/<fornecedor>`, `POST /api/token-router/<fornecedor>/migrate` e `POST /api/token-router/<fornecedor>/recover`; painel do motor e histórico de migrações na aba Fornecedores (`ui.html`/`site/index.html`); `tests/test_token_router.py`.
- **Instalador 100% automático com registro e reabertura dos apps fechados**: `install/INSTALADOR.ps1` deixou de exibir prompts `[S/n]` (`Read-Host`/`Read-AgentChoice` removidos); o Antigravity IDE é fechado automaticamente para aplicar o ajuste do proxy com o executável registrado em `install-reopen.json` (`Save-ClosedAppRecord`/`Get-ClosedAppRecords`/`Restore-ClosedApps` em `install/install_helpers.ps1`) e reaberto ao concluir a instalação (ou em caso de falha); a integração de Claude e OpenCode detectados passou a ser automática; `tests/test_installer.py` ampliado.
- **Aba Monitoramento de agentes e modelos**: `src/antigravity_plugin/monitor.py` com tabela SQLite `monitor_events`, leitura de prompt, registro de erros de carregamento/scripts/failover, rotas `GET /api/monitor`, `GET /api/monitor/export` (TXT/JSON), `POST /api/monitor/event|clear|report` (relatório por e-mail OTP/SMTP), exportação e limpeza de logs na interface; `tests/test_monitor.py`.
- **Atualização automática do systray e do servidor local**: checagem imediata na inicialização da bandeja e a cada 12 h (`ANTIGRAVITY_UPDATE_INTERVAL_MINUTES`, padrão 720), prompt Sim/Não para atualizar e reiniciar com soneca de 2 h (`update_state.json`, limpo no reinício) em `tray/antigravity_tray.ps1`/`tray/update_helpers.ps1`; o servidor local se atualiza/reinicia automaticamente (`/api/server/update`, `/api/server/restart`, `_server_auto_update_loop`) e a interface recupera automaticamente servidores antigos sem exibir mensagem manual de atualização; `tests/test_tray_update.py`.
- **Instalação dos módulos ativados pelo instalador e cofre de tokens por módulo**: `install/INSTALADOR.ps1` ganhou `-SkipModules` e a etapa que executa `install-modules` (comandos estáticos e pinados do catálogo, sem scripts remotos via shell), instalando os pré-requisitos dos módulos ativados e conectando MCP/skills aos agentes detectados (Antigravity IDE, OpenCode, Claude Desktop/CLI e demais); novos comandos `install-modules`, `sync-agents` e `set-module-token`; tabela `module_tokens` com segredos protegidos por DPAPI/chave local (`modules.save_module_token`, `list_module_tokens`, `delete_module_token`, `module_token_env`), rotas `GET/POST /api/modules/tokens` e `DELETE /api/modules/tokens/<id>`, botão **Token** na aba Módulos IA para cadastrar/remover variáveis de ambiente por módulo e injeção automática no ambiente ao executar cada módulo; `tests/test_module_tokens.py`.
- **Sincronização de agentes sem expor caminhos locais**: `sync_mcp_to_agents()` passou a devolver apenas nomes e contagens de agentes conectados, sem caminhos absolutos nem detalhes de erro; testes atualizados.

### Corrigido
- **Erro `Prompt text cannot contain a NUL (U+0000) character` no OpenCode (com qualquer modelo)**: adicionada sanitização recursiva de caracteres NUL (`0x00` cru e `\u0000` em JSON) via `routing.sanitize_nul_chars` e `sanitize_json_payload_bytes` em `/v1/chat/completions`, `/v1/messages`, `apply_relay_model_payload`, `relay_upstream_open`, `_try_model_once` e `agent_tools.py` (memória/sandbox/compactador), com caminho rápido sem sobrecarga quando o payload está limpo e registro automático no Monitoramento; corrigido também o isolamento do teste `test_agent_automation.py` que gravava diretório temporário no `opencode.jsonc` real; `tests/test_opencode_integration.py` ampliado.
- **Correção do travamento em "Working" no gateway**: timeouts de 180 s em `routing.py`, tratamento de `event: error` + `message_stop` no SSE Anthropic, fechamento de `stream_resp`, retry de credencial em timeout/rede, registro de uso e de eventos no monitor; `tests/test_anthropic_bridge.py` e suíte completa.
- **Módulos IA: apenas Ativado e Desativado, todos ativados sem exigência de token e botões com ícone FA + legenda**: `suggested_mode` do catálogo normalizado para `on`; filtro de estado simplificado; todos os botões da interface (161) passaram a ter ícone Font Awesome (`fas`) e texto visível, incluindo os botões Ativado/Desativado, Repositório, Remover token, Fechar, diálogos, notificações, fornecedores, modelos, MCPs, skills e configurações; `tests/test_modules_and_failover.py` ampliado.
- **Instalação global de módulos sem exigir administrador**: quando o Node está em `Program Files`, `install_enabled_modules()` define `npm_config_prefix` na pasta de dados do usuário e a inclui no caminho de execução, evitando `EPERM` ao instalar `beads` e `happy`; tempo limite ampliado para 180 s por ferramenta.
- **Chave mestra local escrita atomicamente e em cache** (`security.py`): elimina falha intermitente de autenticação de segredos (`SecretProtectionError`) quando a chave é recriada durante a execução.
- **Isolamento de dados nos testes de portabilidade e do servidor MCP**: fixação do diretório de dados em `tests/test_linux_portability.py` e `tests/test_mcp_bridge.py`, impedindo alterações na configuração real do usuário e falhas de chave local; suíte completa com 291 testes OK (3 pulados).

## [Não lançado] - 02/01/2027

### Alterado
- **Módulos de IA com apenas dois estados — Ativado e Desativado**: os estados antigos Manual e Automático foram unificados em **Ativado** (`on`), e todos os 21 módulos vêm **ativados por padrão na instalação** (configuração legada é migrada automaticamente; permanece a regra de apenas um orquestrador de equipe ativo por vez e a confirmação explícita para instalar, apagar ou Sincronizar). `modules.py`, `agent_tools.py`, `routing.py`, `mcp_bridge.py`, `ui.html`, `site/index.html` e testes atualizados.

### Corrigido
- **Teste de token e distribuição de modelos**: `providers.validate_credential()` passou a sondar chat real em até 6 modelos compativeis (ignorando classificadores, embeddings e modelos travados/indisponíveis), classificando corretamente HTTP 403 «Insufficient balance» como cota esgotada em vez de «válido»; `pick_credential()` não devolve mais credenciais esgotadas por padrão, impedindo a distribuição de modelos sem token utilizável; `tests/test_token_distribution.py`.
- **Endurecimento de segurança da automação de agentes**: validação estrita de método/caminho/nome no gerador de cliente de API (bloqueio de injeção de código), raízes de diretório autorizadas para busca de símbolos e grafo (bloqueio de leitura arbitrária), proteção de origem local e `confirm=true` nas rotas administrativas de módulos, memória local marcada como dado não confiável e removida no failover entre fornecedores, exigência de módulo ativo para limpar memória e ler sandbox, redação de segredos e expiração em 24 h na sandbox, e tratamento de argumentos malformados no servidor MCP sem encerrar o processo; `tests/test_agent_security.py`.

## [Não lançado] - 01/01/2027

### Adicionado
- **Fase 1 do plano de módulos de IA** (`src/antigravity_plugin/modules.py`, `tests/test_modules_and_failover.py`): catálogo dos 21 módulos organizados em 7 categorias, com registro persistente em `<dados>/modules.json` (padrão DESLIGADO), estados **DESLIGADO | MANUAL | AUTOMÁTICO**, healthcheck não bloqueante, regra de um único orquestrador de equipe ativo, confirmação obrigatória para instalar ou apagar, botão Parar e logs isolados por módulo; failover cross-provider nativo no gateway `/v1` e `/v1/messages` (módulo `freellmapi-router`) com nota opcional de transferência de contexto, apenas em `127.0.0.1`; aba de módulos na interface com filtros, troca de estado, execução, parada e leitura de logs.
- **Automação real de agentes** (`src/antigravity_plugin/agent_tools.py`, `tests/test_agent_automation.py`): memória automática de sessões locais injetada no payload do gateway quando `claude-mem` está em modo automático, métricas do painel de status, sincronização do catálogo de conectores para agentes, limpeza local de gravações (`purge`), preset recomendado de automação e rotas `/api/modules/hud`, `/api/modules/preset`, `/api/modules/sync-agents` e `/api/modules/memory/clear`.
- **Aba Ajuda/Ollama, estrelas globais, catálogo de agentes e ícone circular flutuante de notificações de problemas** na interface, com ajustes no layout dos cards de conectores e no trabalhador de presença.
- **Instalação e desinstalação completas**: `install/INSTALADOR.ps1` com visual moderno, spinner e validações; remoção do repositório da systray e item de desinstalação completa.

### Corrigido
- **Conexão automática ao abrir o site oficial**: sondagem da API local, persistência da porta base e verificação da permissão de rede local antes de acionar `retryConnect(true)`.
- **Lista de modelos enviada ao Antigravity**: exibe apenas modelos saudáveis e com token ativo na seção correspondente.

### Validado
- Suíte completa com 275 testes OK (3 pulados), incluindo os novos testes de módulos, failover e automação de agentes.

## [Não lançado] - 30/12/2026

### Corrigido
- **Systray abre o dashboard automaticamente, sem ficar presa na tela de instalação**: navegadores bloqueiam chamadas automáticas de um site HTTPS para `http://127.0.0.1` (política de acesso à rede local), mesmo com o plugin e a systray em execução; `tray/antigravity_tray.ps1` (`Get-UiUrl` e segunda instância) passou a abrir o painel na mesma origem da API (`http://127.0.0.1:<porta>/`), carregando o dashboard sem gesto adicional. Na página HTTPS, `initApp()` passou a acionar `retryConnect(true)` automaticamente quando há `?api_port` ou porta salva, armou `armAutoRetryOnGesture()`/`disarmAutoRetryOnGesture()` para aproveitar o primeiro gesto do usuário e `.ob` ganhou espaço inferior para o botão não ficar coberto pelo aviso de cookies; `tests/test_tray.py` e `tests/test_plugin.py` atualizados, `tests/test_onboarding_branding.py` criado.
- **Nenhum traço do repositório do GitHub na interface ou no bootstrap do instalador**: removidos da tela inicial o bloco "Alternativa: clonar o repositório", o link de arquivo `.zip` do GitHub, "Ver INSTALADOR.ps1 no GitHub" e "LEIA-ME (guia completo)"; o comando de instalação, o link do instalador na faixa da systray e `$zipUrl` no bootstrap de `install/INSTALADOR.ps1` agora apontam para `https://antigravity.canalqb.com.br/INSTALADOR.ps1` e `https://antigravity.canalqb.com.br/antigravity_plugin.zip`; `scripts/build_site.py` gera e publica ambos (sem segredos, sem histórico do Git); artefatos gerados ignorados pelo Git; log do complemento deixou de exibir endereço externo.

### Validado
- **Fluxo real da systray no Chrome**: ao abrir `http://127.0.0.1:50998/` (endereço passado a abrir pela systray), o dashboard apareceu de imediato sem tela de onboarding, com `systray: ativo`, 50 cards de conectores, 24 cards de habilidades, zero links do GitHub e zero erros de console; cópia instalada sincronizada e bandeja reiniciada.
- **Site oficial atualizado**: `https://antigravity.canalqb.com.br/` publicado sem menções ao GitHub, servindo `INSTALADOR.ps1` (35.747 bytes) e `antigravity_plugin.zip` (5.268.755 bytes) no próprio domínio; suíte completa com 254 testes OK (3 pulados).

## [Não lançado] - 29/12/2026

### Validado
- **Site oficial publicado e validado**: `site/index.html` publicado no projeto `antigravity-plugin-canalqb`; `https://antigravity.canalqb.com.br/` passou a servir a versão com aba de habilidades, guarda de onboarding e cards de MCPs com logotipo e nota (184.412 bytes); validação em navegador (1366×900 e 390×844) com 50 cards de MCPs (logotipo, reserva em iniciais, `Nota 5 de 5, excelente`, descrição em português do Brasil, link seguro) e 24 cards de habilidades, sem erros do código do site.
- **Cópia instalada sincronizada e serviço reiniciado**: todos os 28 arquivos de `src/antigravity_plugin` na instalação em `%LOCALAPPDATA%\Programs\antigravity-plugin-canalqb` conferem com o repositório (catálogo de 10.000 itens e interface com logotipo e nota); após reiniciar o processo do serviço com `ensure-server`, `/` respondeu em 0,132 s com `mcpLogoHtml` e `mcpRatingHtml`, `/api/status` em 0,365 s, `/api/mcps?page_size=2` devolveu `logo` e `rating` (5 e 2) e `/api/skills?page_size=2` devolveu total 4.575.
- **Envio real de relatórios por e-mail**: credenciais Gmail configuradas apenas no arquivo local ignorado `nao_enviar_para_github/smtp.env`; fluxo completo confirmado com código de 8 dígitos recebido no Gmail, sessão autenticada e mensagem `[NOVO RELATÓRIO] - Geral` entregue na caixa de entrada.
- **Instalação real corrigida**: a pasta `%LOCALAPPDATA%\Programs\antigravity-plugin-canalqb` não possui mais o diretório aninhado `src\src\antigravity_plugin`; o pacote do plugin está em `src\antigravity_plugin\__main__.py`.
- **Suíte completa de testes**: 250 testes OK (3 pulados) com `python -m unittest discover -s tests` e `PYTHONPATH=src`; validação visual em navegador (1366×900 e 390×844) sem erros de console na aba de MCPs e de habilidades.

### Adicionado
- **Aba MCPs com logotipo próprio e nota de qualidade de 1 a 5**: catálogo `src/antigravity_plugin/mcps_catalog.json` enriquecido com `logo` e `rating` em todos os 10.000 itens; `scripts/mcp_descriptions.py` (`item_logo`, `descriptive_rating`, `translate_items`) escolhe a imagem da página, o avatar do autor no GitHub, o ícone da fonte ou as iniciais do nome, e calcula a nota descritiva (descrição real, tamanho, logo, quantidade e força das fontes); `/api/mcps` devolve `logo` validado e `rating` entre 1 e 5; cards de MCPs e o diretório de Configurações usam `mcpLogoHtml`, `mcpRatingHtml` e `mcpInitials`, com imagem protegida contra referenciador e reserva em iniciais; `site/index.html` regenerado; testes `McpsRatingAndLogoTests` e `ReportHttpTests`.
- **Tradução em lote das descrições de MCPs concluída**: 5.919 descrições únicas traduzidas para português do Brasil (5.927 descrições reais, 4.073 explicações temáticas de reserva, zero descrições vazias), reutilizando o cache compartilhado em `%LOCALAPPDATA%\antigravity-plugin-canalqb`; `scripts/skill_descriptions.py` passou a usar `clients5.google.com/translate_a/t` com agente de navegador, `translate_batch` com até 20 consultas por requisição e limite de 5.000 caracteres na URL, novas tentativas com espera crescente, cache imediato por item e leitura dos formatos em lote e antigo (`_parse_translate_payload`); `translate_description` deixou de gravar falhas passageiras no cache; `looks_portuguese` exige pista forte de português.
- **Aba MCPs: logotipo e nota** nos cards principais e no diretório de Configurações, com `alt=""`, `loading="lazy"`, `referrerpolicy="no-referrer"`, fallback de iniciais e bloqueio de endereço de logo que não seja `http(s)`.
- **Aba skill / Habilidades com catálogo real de habilidades e cards completos**: coletor `scripts/build_skills_catalog.py` e módulo `scripts/skill_descriptions.py` reunem habilidades das fontes da lista `skillagentes.txt` (Skills.sh, SkillsMP, LobeHub, FindSkills, ClawHub, AgenticSkills, Anthropic Skills, Awesome Agent Skills, Awesome Copilot, Agensi, SkillHub, Agent Skills Hub, Skills Playground, AI Skills, SkillMD, MCP Market e Skill Sets), com deduplicação por slug normalizado, URL canônica e autor, distribuição equilibrada entre fontes, descrições traduzidas para português do Brasil com cache local fora do repositório, fallback descritivo em português e logo por item (imagem da página, avatar do autor ou ícone da fonte, com iniciais como reserva). Rota `/api/skills` em `src/antigravity_plugin/server.py` com busca, filtro por fonte, paginação e validação estrita de URLs; `ui.html` substitui a lista estática por cards com logo, nome, descrição em português, link e fontes, busca com debounce, filtro, paginação, acessibilidade (`aria-label`, `aria-live`), proteção contra respostas obsoletas e `ov-skills` alimentado pelo catálogo; `site/index.html` regenerado; testes `SkillsCatalogTabTests`, `SkillDescriptionTests`, `SkillsCollectorTests` e `ReportHttpTests`.
- **Diretório de MCPs em Configurações** (`src/antigravity_plugin/ui.html`): nova seção "MCPs localizados e cadastrados" com a mesma aparência dos cards internos do projeto (grade `.agents-grid`, `.agent-card`, ícone com iniciais, descrição curta, tipo, fornecedor "Por <fonte>" e link para a página original), busca com debounce de 350 ms, filtros **Todos / Clientes / Servidores**, contagem do catálogo em pt-BR e atalho para a aba completa de MCPs. Usa somente o CSS interno (nenhum CSS externo da referência), os dados reais de `/api/mcps` e filtros que atualizam os botões e o corpo sem recriar a seção; testes `SettingsMcpsDirectoryTests` em `tests/test_plugin.py`; `site/index.html` regenerado.
- **Atualização automática em segundo plano na bandeja** (design em `docs/superpowers/specs/2026-12-27-systray-auto-update-design.md`): `tray/update_helpers.ps1` (leitura tolerante de `update_state.json`, intervalo, deduplicação de notificação, processo oculto), `tray/restart_for_update.ps1` (aguarda a bandeja antiga, reinicia serviço e servidor da interface, limpa `pending_restart`, relança a bandeja) e fluxo sem modal em `tray/antigravity_tray.ps1` (item **Reiniciar para atualizar**, balão único por commit via `--mark-notified`).
- `updater.py`: travas `update_run.lock`/`update_copy.lock` com recuperação de trava obsoleta, manifesto `update_manifest.json` (remoção de obsoletos apenas do manifesto), cópia arquivo por arquivo com retentativa, `pending_restart`, `last_check_at`/`last_error`, `state()`, `clear_pending_restart()`, `mark_notified()`.
- CLI `update --state`, `--clear-pending`, `--mark-notified <commit>`; `ensure_server` aguarda a trava de cópia e limpa `pending_restart` ao subir um servidor novo.
- Testes `tests/test_updater_background.py` (17) e `tests/test_tray_update.py` (10; executados apenas com `powershell.exe` disponível).
- Portabilidade: `security.py` com import lazy de `ctypes.wintypes` e proteção local forte (`secret.key` 0600, SHA-256 + HMAC-SHA256, prefixo `lkey:v1:`) fora do Windows; `startup.py` e `start_tray()` como no-op fora do Windows; `paths.py` com XDG; `tests/test_linux_portability.py`.

### Corrigido
- **`/api/status` deixou de bloquear enquanto o complemento local é verificado**: `src/antigravity_plugin/proxy_manager.py` ganhou cache de curta duração (10 s) com trava, contador de geração e atualização em segundo plano (`invalidate_service_status`, `prewarm_service_status`, `service_status_fast`); `status_snapshot()` usa o valor em cache ou responde `verificando` sem esperar o processo Node, e `make_server()` pré-aquece a verificação; `start_service` e `stop_service` atualizam ou invalidam o cache; testes `ServiceStatusCacheTests` em `tests/test_plugin.py`.
- **Tradução de descrições de MCPs e habilidades deixou de gravar resultado vazio como definitivo**: falhas passageiras não vão para o cache e o lote pendente não é mais descartado com texto genérico; `translate_items` traduz apenas o primeiro lote por execução e preserva a descrição real até a tradução ficar disponível; `stage_enrich` recebe `max_translate` e reaplica a nota após a tradução.
- **Modelos sem token ativo deixam de aparecer na lista do Antigravity e no gateway**: `providers.list_models`, `list_gateway_models`, `resolve_gateway_model`, `get_model`, `list_antigravity_models_state`, `set_antigravity_models` e `enable_free_models_in_antigravity` exigem token ativo/decifrável quando `auth_type != 'none'`; `proxy_manager._build_addon_model_list`/`write_addon_models`/`sync_antigravity_models_from_file` pulam esses modelos (`skipped_no_token`, `tokenless_skipped`) e `routing._try_model_once` responde `sem_token` sem chamada HTTP. UI mostra "sem token — fora da lista" e recusa adicionar com aviso.
- `update_state.json` e o fluxo da bandeja: falha em segundo plano fica só em `tray.log`; nenhuma atualização reinicia o plugin sozinha.
- **Onboarding em acesso remoto não cai mais sozinho no dashboard** (site em `https://antigravity.canalqb.com.br/`): sem `?api_port` válido nem `localStorage.apc_api_base`, `initApp()` mantém a tela de instalação e não consulta o backend automaticamente; a conexão só acontece pelo botão **Já instalei — conectar agora**. `showOnboarding(autoRetry)` só agenda a verificação a cada 5 s quando há porta/base explícita; inicialização extraída para `initApp()` e coberta por `OnboardingGuardTests` em `tests/test_plugin.py` (sem porta, com porta online e com porta offline). `site/index.html` regenerado.
- **`?api_port` preservado durante o init**: `resolveApiBase()` marca `API_PORT_FROM_URL` antes de a URL ser limpa, garantindo a conexão com o plugin local na porta informada (`86d2876`).
- **Aba skill / Habilidades e guarda de onboarding remoto**: nova aba com cards das habilidades do plugin, cards na Visão geral e verificação de acesso remoto sem `api_port` (`febbe84`).

## [1.2.1] — 27/12/2026

### Corrigido
- **Central de notificações: abrir o detalhe de uma notificação** deixava de funcionar com `Uncaught TypeError: ico is not a function at explainNotif` porque a variável local `ico` (ícone de severidade) sombreava a função global `ico()` usada no botão **Revalidar token**. A variável local foi renomeada para `sevIcon` (e, por segurança, `ico` para `dialogIco` em `uiConfirm`), restaurando o botão com o ícone correto. `site/index.html` regenerado.

## [1.2.0] — 27/12/2026

### Adicionado
- **Botão "Revalidar todas"** na Central de notificações e rota `POST /api/notifications/revalidate-all`: revalida todos os tokens pendentes de uma vez; cada notificação resolvida é **excluída imediatamente**, junto com o seu histórico de eventos.
- **Identidade própria de notificação no Windows**: AUMID `CanalQb.AntigravityPlugin` com nome de exibição **Antigravity CanalQb** e o ícone do tray, para que as notificações apareçam como "Antigravity CanalQb" em vez de "Windows PowerShell 5.1"; envio por toast nativo (WinRT) com queda para balão quando indisponível.

### Corrigido
- **Ícone da systray** abre o site oficial `https://antigravity.canalqb.com.br/` (com `?api_port=<porta>`) em vez de `http://127.0.0.1:50998/`; a segunda instância, o comando `ensure-server --open` e o resumo do instalador também apontam para o site.
- **Notificações resolvidas** deixam de aguardar 1 hora: ao validar o token, a notificação resolvida é excluída imediatamente na revalidação manual, automática ou em lote.

## [1.1.0] — 27/12/2026

### Adicionado
- **Integração com o OpenCode** (`src/antigravity_plugin/opencode_integration.py`): valida e corrige o `~/.config/opencode/opencode.jsonc` (JSONC com comentários `//` e `/* */`, vírgulas finais, vírgulas duplicadas/sobrando/ausentes, BOM) preservando comentários, formatação, CRLF e os provedores/modelos originais, sem incluir provedores adicionais além dos criados pelo próprio usuário.
- Inserção/atualização do provedor `antigravity-canalqb` dentro de `"provider"` apontando para o gateway local OpenAI-compatível (`http://127.0.0.1:<web_port>/v1`) com os modelos liberados na aba **Modelos no Antigravity**; backup `.bak-AAAAMMDD-HHMMSS` antes de qualquer gravação; sincronização idempotente.
- Novas rotas `GET /api/opencode` e `POST /api/opencode/sync` (`{"repair_only": true}` só corrige a sintaxe), novos comandos CLI `sync-opencode [--repair-only]` e `opencode-status`, passo `sync-opencode` no `INSTALADOR.ps1`, sincronização automática ao iniciar o servidor e ao alterar o catálogo, e painel **OpenCode (opencode.jsonc)** na aba **Modelos no Antigravity** (ui.html e site/index.html) com os botões *Corrigir JSONC* e *Integrar / sincronizar OpenCode*.
- Cartão do OpenCode em **Agentes de IA** passa a exibir o selo *integrado ao gateway* quando o arquivo está integrado. Testes em `tests/test_opencode_integration.py`.
- Filtro de modelos não-chat na sincronização OpenCode: embeddings, rerankers, geração de imagem/vídeo/áudio, OCR, transcrição, TTS e guardas de segurança ficam de fora do bloco `antigravity-canalqb` (são inaceitáveis como modelo de conversa no OpenCode); apenas modelos de chat de texto são injetados (1.105 modelos em vez dos 1.530 brutos).
- **Aba "Lista de MCPs"** (`src/antigravity_plugin/mcps_catalog.json`, `scripts/build_mcp_catalog.py`): catálogo com 10.000 itens únicos de 5 fontes, paginação de 50 por página, busca por nome/descrição, filtros de Cliente/Servidor e fonte, cards com explicação simples e link para a página original; endpoint `GET /api/mcps` com cache por data de modificação.
- **Sistema de Relatórios** em Configurações (`src/antigravity_plugin/user_reports.py`, tabelas em `db.py`): botão "Reportar problema ou enviar sugestão" com verificação por código de 8 dígitos via e-mail (OTP de 5 minutos, uso único, hash com salt, limite de tentativas, cooldown de reenvio, limites por IP/e-mail, sem enumeração e sem registro do código), sessão HttpOnly/SameSite=Strict/Secure em HTTPS + CSRF, e envio SMTP Gmail 587 STARTTLS com assunto `[NOVO RELATÓRIO] - [ABA SELECIONADA]`. Credenciais ficam apenas no ambiente ou em `nao_enviar_para_github/smtp.env` (fora do Git).
- **Instalador interativo** (`install/INSTALADOR.ps1`): detecta agentes instalados, mantém o Antigravity IDE obrigatório como padrão, pergunta em quais agentes detectados trabalhar e exibe a tabela "Testes feitos (validados nesta máquina)" versus "Experimental".
- Testes automatizados de OTP, CSRF, sessão, rate limit, formato do e-mail, quebras de linha, TLS SMTP e endpoints `/api/mcps` em `tests/test_user_reports.py`.
- **Verificação periódica automática de fornecedores** (`auto_sync.py`, rota `GET /api/auto-sync`, comando CLI `auto-sync`): intervalo padrão de 360 minutos (mínimo 15) e remoção reversível de modelos indisponíveis.
- **Configuração SMTP local protegida** (`smtp` no CLI): usuário e senha de aplicativo cifrados com DPAPI, com suporte a `EMAIL_USER`/`EMAIL_PASSWORD` e `nao_enviar_para_github/smtp.env` (fora do Git).
- **OpenCode com variantes de reasoning**: modelos com reasoning recebem a variante `--thinking-disabled` (`reasoning=false`), ordenação alfabética idempotente de provedores e modelos, comentários preservados no `opencode.jsonc` e filtro de modelos não-chat.
- **Guia de portabilidade Linux** (`docs/PORTABILIDADE_LINUX.md`).

### Corrigido
- **Instalador** (`install/INSTALADOR.ps1` e `install/install_helpers.ps1`): encerra processos do plugin antes de copiar os arquivos e sincroniza os diretórios sem criar `src\src\antigravity_plugin` aninhado.
- Diagnóstico do proxy no systray e recuperação automática quando o gateway local está indisponível.

### Documentação
- `PENDENCIAS.md` atualizado com critérios de validação e status dos itens.

## [1.0.0] — 19/12/2026

### Adicionado
- **Google Integration Manager** (`src/antigravity_plugin/google_manager.py` + aba **Configurações Google**): painel central com 13 serviços Google (AdSense, GA4, Google Tag/GTM, Search Console, Google Ads, Consent Mode V2, Merchant Center, Business Profile, Maps Platform, reCAPTCHA, OAuth/Identity, conta de serviço e outras APIs), validação de formatos, ativação/desativação, revogação de credenciais, histórico/logs, exportação/importação pública sem segredos e dashboard de status. Credenciais privadas cifradas por DPAPI.
- Integração do site com Google: `site/google-integration.js` (Consent Mode V2 + banner de cookies, GTM, Google Tag/GA4, AdSense, verificação do Search Console, Maps e reCAPTCHA), `site/google-config.js`, `site/ads.txt`, `site/sitemap.xml` e `site/robots.txt` gerados por `scripts/build_site.py`.
- Página na web em **https://antigravity.canalqb.com.br/** (Cloudflare Pages a partir de `site/`): mostra instalação passo a passo no PowerShell com o link do `INSTALADOR.ps1` quando o plugin local não está rodando; conecta-se à API local `127.0.0.1:50998` (CORS restrito aos domínios CanalQb).
- 42 fornecedores integrados na aba Fornecedores, cada um com o link **Obter token** (onde criar a chave) e edição de URL base/endpoint/autenticação.
- Botão **+ Adicionar modelo customizado** (abas Modelos e Visão geral) com dica de uso.
- Listas/tabelas com 5 linhas visíveis + barra de rolagem e filtro de pesquisa instantâneo em qualquer coluna (Fornecedores, Modelos, Preferências, Notificações).
- `scripts/build_site.py`, `scripts/deploy_cloudflare.ps1`, `wrangler.toml` para publicar o site.

### Corrigido (ajustes pós-teste em 19/12/2026)
- Sincronização de catálogos NVIDIA NIM e TokenRouter: corrigido `Erro interno (IntegrityError)` causado por modelos importados/salvos (manuais) e duplicatas retornadas pelo provedor; modelos manuais são atualizados e nunca marcados indisponíveis por ausência no catálogo.
- Eliminados os prompts/console piscando durante o uso: subprocessos Node/PowerShell do servidor e do CLI agora usam `CREATE_NO_WINDOW`/`pythonw.exe` em segundo plano.
- Ícone da systray promovido no Windows 11 (`IsPromoted=1`) para aparecer na área de notificação em vez de ficar oculto na seta `^`.
- Removidos caminhos fixos de usuário (`C:\Users\Qb`) dos scripts e documentos; agora usa `%USERPROFILE%`, `%LOCALAPPDATA%`, `%APPDATA%` e `$HOME`.
- `INSTALADOR.ps1` autossuficiente: se baixado sozinho pelo site, baixa o repositório `.zip` do GitHub e continua a instalação.

- Produto **Antigravity plugin canalqb** (identificador `antigravity-plugin-canalqb`), com versão única em `VERSION`.
- Núcleo Python `src/antigravity_plugin` (somente biblioteca padrão):
  - banco SQLite local com provedores, credenciais, modelos, configurações por modelo, preferências, uso, histórico de sincronização, notificações, configurações e histórico de configurações;
  - credenciais protegidas com Windows DPAPI (usuário atual), sem exibição do token completo e sem registro em logs;
  - múltiplos tokens por fornecedor com prioridade, validação e classificação de erros (401/402/403/404/429/5xx);
  - fornecedores integrados NVIDIA NIM, TokenRouter, OpenRouter, Hugging Face e Ollama local, além de fornecedores Custom;
  - sincronização de catálogos com carência de 2 sincronizações antes de marcar modelo como indisponível, proteção contra queda brusca e preservação do histórico;
  - motor de preferências por finalidade (modelo principal, alternativos sem limite, failover de token e de modelo autorizado);
  - notificações internas com agrupamento e central de notificações;
  - integração com o proxy `antigravity-add-model` em `http://127.0.0.1:50999`, gerando `custom_models.json` com chaves cifradas em `local-gcm`;
  - configuração de porta de acesso (padrão 50999) com validação, teste de porta livre, reinício controlado e reversão automática;
  - interface web local em `http://127.0.0.1:50998` (Visão geral, Fornecedores, Modelos, Meu modelo preferido, Notificações, Configurações, Sobre);
  - editor Simples/Avançado por modelo (invoke_url, stream, payload, model, state, headers, timeout, limites e parâmetros JSON);
  - CLI `python -m antigravity_plugin` (init, status, service, set-port, sync, notifications, startup, serve, ensure-server, probe, validate, write-addon, about).
- Systray Windows em PowerShell/WinForms (`tray/antigravity_tray.ps1` + `tray/launch_tray.vbs`):
  - ícone `assets/tray.ico` multi-tamanho (16, 20, 24, 32, 48, 64, 256) gerado a partir do PNG original;
  - clique esquerdo abre a interface; clique direito abre o menu de contexto;
  - menu com versão, estado, porta, configurações, alterar porta, atualizar catálogos, central de notificações, serviço (iniciar/parar/reiniciar), iniciar com o Windows, logs, sobre e sair;
  - instância única por mutex e recriação do ícone quando o Explorer reinicia;
  - balões de notificação do Windows.
- Autoinstalador `install/INSTALADOR.ps1`:
  - instalação por usuário em `%LOCALAPPDATA%\Programs\antigravity-plugin-canalqb`;
  - validação/instalação de Node.js 22.13+, Git e Python 3.10+ via winget quando disponível;
  - integração com o instalador anterior (`INSTALAR_DO_ZERO.ps1`) e links oficiais;
  - atalho no Menu Iniciar, atalho opcional na Área de Trabalho, registro em Aplicativos instalados, início com o Windows, instalação silenciosa (`-Silent`, `/PORT=NNNNN`) e desinstalação com preservação de dados por padrão.
- Assistente de sondagem para NVIDIA NIM local (`/api/probe`): detecta SO, CPU, RAM, GPU, Docker, WSL2 e espaço em disco; não instala containers sem confirmação.
- Documentação `README.md`, `LEIA-ME.txt`, `DOCUMENTACAO_COMPLETA.md` e testes unitários (`tests/test_plugin.py`).
