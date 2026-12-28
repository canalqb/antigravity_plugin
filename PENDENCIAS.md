# Pendências e Concluídos — Antigravity CanalQb

Atualizado em: 28/12/2026
Repositório: `C:\Users\Qb\Desktop\abc` (branch `main`)

## Resumo

| Situação | Quantidade |
|---|---:|
| Concluídos | 42 |
| Pendentes | 1 (aguarda ação do usuário) |
| **Total** | **43** |

---

## Concluídos (42)

| # | Item | Evidência |
|---|---|---|
| 1 | Plugin base + gateway OpenAI-compatible local em `http://127.0.0.1:50998/v1` com relay, retry e failover | `src/antigravity_plugin/` — servidor ativo na porta 50998 |
| 2 | Ícone na bandeja do Windows (systray) com menu, notificações e atalhos | `tray/antigravity_tray.ps1` |
| 3 | Atualizador automático via GitHub | `updater.py`, `update_state.json` |
| 4 | Site oficial em Cloudflare Pages (`https://antigravity.canalqb.com.br/`) gerado a partir da UI | `scripts/build_site.py`, `site/index.html` |
| 5 | AdSense, GA4 e Consent Mode V2 no site | `site/index.html` |
| 6 | Imagem OG em JPEG, rodapé Pix/TXT, URL limpa e presença online | `presence.py`, `site/` |
| 7 | Aba "Agentes de IA" com 319 cards, detecção local, notas e modal com caminhos | `ui.html`, `editors.py` |
| 8 | Integrações Antigravity, WorkBuddy, Kimi, Claude Desktop e OpenCode | `editors.py`, `claude_integration.py`, `opencode_integration.py` |
| 9 | Claude Desktop conectado ao gateway via `/v1/messages` + MCP local `antigravity-canalqb` (`list_gateway_models`, `ask_gateway_model`, `gateway_status`) | `claude_integration.py`, `mcp_bridge.py` — commit `6349d0d` |
| 10 | Mapeamento de nomes Anthropic do Claude Desktop para modelos reais do gateway, com `modelDiscoveryEnabled=false` | commit `3837d39` |
| 11 | Aba "Lista de MCPs": catálogo com 10.000 MCPs paginado (50/página), busca, filtro Cliente/Servidor/fonte, cards com nome, explicação, link e tipo | `mcps_catalog.json`, `/api/mcps`, `ui.html` — commit `1e4881a` |
| 12 | Sistema de Relatórios em Configurações: OTP 8 dígitos (5 min, uso único, hash+salt, tentativas limitadas, cooldown, rate limit), sessão HttpOnly/SameSite=Strict/Secure, CSRF, e-mail Gmail STARTTLS, descrição até 3000 com quebras | `user_reports.py`, `server.py`, `ui.html`, `tests/test_user_reports.py` — commit `1e4881a` |
| 13 | Instalador `.ps1` interativo: detecta agentes instalados, pergunta em quais trabalhar, Antigravity obrigatório, tabela "testes feitos" vs "experimental" | `install/INSTALADOR.ps1` — commit `1e4881a` |
| 14 | Correção da lista de modelos do OpenCode: removeu modelos não-chat (imagem, vídeo, áudio, voz, música, OCR, guardas) e variantes batch do bloco `antigravity-canalqb` | `opencode_integration.py`, `tests/test_opencode_integration.py` — commit `1c3fcc2` |
| 15 | Correção de performance da remoção de modelos no Antigravity (`agRemoveModel`) | `editors.py`, `/api/antigravity-models/remove` — commit `4408e66` |
| 16 | Reconexão do OpenCode ao gateway local sem provedores extras (`tokenrouter` removido, provedores originais preservados) | `opencode.jsonc` reconstruído e validado |
| 17 | Documentação do projeto (README, documentação completa, changelog e regras) | `README.md`, `DOCUMENTACAO_COMPLETA.md`, `CHANGELOG.md` |
| 18 | **Ordenação alfabética de fornecedores e modelos no `opencode.jsonc`** (comentários preservados e idempotente) | `opencode_integration.py`, 5 provedores e 1.317 modelos em ordem alfabética; commits `9f48fe7` e `30277db` |
| 19 | **Reaplicação do filtro de modelos e reinício do serviço local** (instância única, 906 modelos selecionados + 411 variantes) | serviço reiniciado em `127.0.0.1:50998`; `sync-opencode --json` estável; isolamento de `ANTIGRAVITY_OPENCODE_CONFIG` em `test_plugin.py`, `test_user_reports.py` e `test_auto_sync.py` eliminou sobrescritas pelos testes (causa do `Unauthorized`/modelo sumido) |
| 20 | **Verificação periódica automática de fornecedores** — worker no serviço local, intervalo configurável (padrão 360 min, mín. 15), remoção reversível (`unavailable`, nunca exclusão) | `auto_sync.py`, `/api/auto-sync`, comando `auto-sync`, `tests/test_auto_sync.py` (5 OK) — commit `e0ce9aa` |
| 21 | **Aba MCPs: descrições reais** em vez de texto genérico "listado em ..." | `scripts/mcp_descriptions.py`, `scripts/refresh_mcp_catalog.py`, `mcps_catalog.json`: **5.927 descrições reais** das páginas de origem + **4.073 explicações temáticas em português** quando a origem bloqueia; **0 descrições genéricas**; `/api/mcps` validado ao vivo |
| 22 | **Aba MCPs: cobertura do LobeHub ampliada** de 1 para **2.016 itens** | `collect_lobehub()` lê `https://lobehub.com/sitemap/mcp.xml` (9.233 URLs); catálogo equilibrado entre 5 fontes: Glama 3.363, MCPMarket 2.358, PulseMCP 2.058, LobeHub 2.016, mcp.so 2.000 |
| 23 | **Variantes `thinking=disabled` e `thinking=enabled`** para todos os modelos com reasoning no OpenCode e resolução no gateway | `opencode_integration._model_variants`, `providers.THINKING_DISABLED_SUFFIX`, `server._handle_v1_chat`; 411 modelos com reasoning → 1.317 entradas no bloco; testado via `/v1/chat/completions` (HTTP 200) |
| 24 | **Preview visual da imagem OG no X e no Facebook** | `assets/og-image.jpg` 1200×630 (1,91:1), 75 KB, sem corte de texto; URL pública `https://antigravity.canalqb.com.br/assets/og-image.jpg` HTTP 200 byte-idêntica ao arquivo local; meta tags `og:image` e `twitter:image` presentes |
| 25 | **Avaliação do projeto `jacksonjp0311-gif/cortex-artificial-cognition`** | `AVALIACAO_CORTEX.md`: MIT, 170 estrelas, 58 issues abertas, BYOK/serviços locais/autoinício e errata pública de métricas; parecer = **não adotar** |
| 26 | **Configuração local protegida do SMTP** para relatórios (DPAPI, sem senha em texto, logs ou histórico) | `user_reports.configure_smtp`/`smtp_status`, comando `smtp` (interativo, `--status`, `--clear`), `tests/test_user_reports.py` (34 OK) — commit `c721b3c` |
| 27 | **Suíte completa de testes + validação UI/API ao vivo + `update_state.json`** | 132 testes OK em 7 arquivos; `/`, `/api/status`, `/api/opencode`, `/api/mcps`, `/api/reports/session`, `/api/auto-sync`, `/v1/models` todos HTTP 200; `update --mark-current --json` aponta para o commit final |
| 28 | **Correção do instalador (parte 1): encerra processos do plugin antes de copiar e evita `src\src` aninhado** (`Get-PluginProcessIds`, `Stop-PluginProcesses`, `Sync-PluginDirectories`, validação de `src\antigravity_plugin\__main__.py`) | `install/INSTALADOR.ps1`, `install/install_helpers.ps1`, `tests/test_installer.py` (4 OK); suíte completa com 146 testes OK; commit local `1e55a59` |
| 29 | **Diagnóstico do `Post "http://127.0.0.1:50999/v1internal:loadCodeAssist": connection refused`** | Portas 50998 e 50999 escutando; `GET /v1/models` HTTP 200; `tray.log` das 07:00:11 registra `No module named antigravity_plugin` na instalação real (com `src\src\antigravity_plugin` aninhado); a recusa ocorreu na janela de reinício do proxy (~07:00:11–07:00:23) e voltou ao normal após o addon subir |
| 30 | **Validação das propostas Linux (`opencode-linux.md` e `instalacao.md`)** | Guia validado adicionado em `docs/PORTABILIDADE_LINUX.md`: modo gateway via `PYTHONPATH=src` + `ANTIGRAVITY_PLUGIN_DATA_DIR`, endpoints, config OpenCode e lista dos bloqueios reais de portabilidade; itens específicos do ambiente Termux não entraram no repositório |
| 31 | **Systray abre o site oficial e notificações com identidade "Antigravity CanalQb"** | `tray/antigravity_tray.ps1`: `Get-UiUrl` sempre `https://antigravity.canalqb.com.br/?api_port=<porta>`, segunda instância e "Abrir Provedores e Modelos" idem; AUMID `CanalQb.AntigravityPlugin` com `DisplayName=Antigravity CanalQb` e `IconUri` em `HKCU:\Software\Classes\AppUserModelId`, toast WinRT e fallback de balão; `ensure-server --open` e `INSTALADOR.ps1` apontam para o site; `tests/test_tray.py` (6 OK) |
| 32 | **Central de notificações: botão "Revalidar todas" e exclusão imediata da notificação resolvida** | `notifications.revalidate_all_notifications`, `revalidate_notification`/`process_due_revalidations` com `deleted=True` e remoção de `notification_events`; rota `POST /api/notifications/revalidate-all`; botão `revalidateAllNotifs` em `ui.html`; `tests/test_plugin.py` (52 OK) e `tests/test_tray.py` (6 OK) |
| 33 | **Correção do `TypeError: ico is not a function` ao abrir o detalhe de uma notificação** (`const ico` local sombreava a função global `ico()` em `explainNotif`; ajuste preventivo equivalente em `uiConfirm`) | `src/antigravity_plugin/ui.html` (`sevIcon` e `dialogIco`), `site/index.html` regenerado por `scripts/build_site.py`; teste RED/GREEN em `tests/test_tray.py` (7 OK) executando `explainNotif` no Node; versão 1.2.1 |
| 34 | **`update_state.json` atualizado após o envio da v1.2.1** | `git push origin main` via SSH confirmado; `python -m antigravity_plugin update --mark-current --json` gravou o commit remoto e a versão 1.2.1 no marcador local |
| 35 | **Regra da lista Antigravity: modelos sem token de acesso não permanecem mais na lista** | `providers.py` (`_conn_has_access_token`, `list_models(include_tokenless=False)`, `list_gateway_models`, `resolve_gateway_model`, `get_model`, `list_antigravity_models_state`, `set_antigravity_models` com `skipped`, `enable_free_models_in_antigravity`), `proxy_manager.py` (`_build_addon_model_list` 3-tupla com `skipped`, `write_addon_models().skipped_no_token`, `sync_antigravity_models_from_file` com `file_ids`/`matched_ids`/`tokenless_skipped`, `_provider_for_url` honra `entry["provider"]`), `routing.py` (`_try_model_once` → `sem_token` sem chamada HTTP, `retest_unavailable_models`), `ui.html` (seção "Sem token — fora da lista", badge `sem token — fora da lista`, aviso ao tentar adicionar); `site/index.html` regenerado; `AntigravityTokenRuleTests` (11 testes do commit `a8a27ef`) verdes; testes legados ajustados com credenciais explícitas |
| 36 | **Atualização automática em segundo plano na bandeja (Abordagem 1)** | `updater.py` reescrito (travas `update_run.lock`/`update_copy.lock` com recuperação de trava obsoleta, manifesto `update_manifest.json`, cópia arquivo por arquivo com retentativa, `pending_restart`, `last_check_at`/`last_error`, `state()`, `clear_pending_restart()`, `mark_notified()`); CLI `update --state/--clear-pending/--mark-notified`; `server.ensure_server()` aguarda a trava de cópia e limpa `pending_restart`; `tray/update_helpers.ps1` (novo), `tray/restart_for_update.ps1` (novo) e `tray/antigravity_tray.ps1` sem `Show-UpdateModal`/reinício automático, com item "Reiniciar para atualizar", balão único por commit e timer de 1 s para o processo oculto; `tests/test_updater_background.py` (17 OK) e `tests/test_tray_update.py` (10 testes, executados no Windows onde há `powershell.exe`) |
| 37 | **Portabilidade Linux (código)** | `security.py` com import lazy de `ctypes.wintypes` e proteção local `secret.key` (0600, SHA-256 + HMAC-SHA256, prefixo `lkey:v1:`; `b64:` legado continua legível); `startup.py` no-op fora do Windows; `paths.py` com `XDG_DATA_HOME`/`~/.local/share`; `proxy_manager.start_tray()` no-op fora do Windows; `tests/test_linux_portability.py` (7 OK); `docs/PORTABILIDADE_LINUX.md` atualizado |
| 38 | **Aba skill / Habilidades e guarda de onboarding para acesso remoto** | `src/antigravity_plugin/ui.html`: aba `skill` com `SKILL_ITEMS`/`renderSkill`/`loadSkill`, cards na Visão geral e `hasApiPort` no init remoto; `site/index.html` regenerado; commit `febbe84` |
| 39 | **`?api_port` preservado antes do init** | `resolveApiBase()` marca `API_PORT_FROM_URL`; init remoto usa a porta informada antes de `cleanLocationBar()`; `site/index.html` regenerado; commit `86d2876` |
| 40 | **Onboarding remoto não inicia conexão automática sem porta/base explícita** | `showOnboarding(autoRetry)` com timer de 5 s apenas quando `API_PORT_FROM_URL` ou `localStorage.apc_api_base` está presente; sem porta, a tela de instalação permanece e a conexão ocorre só por **Já instalei — conectar agora**; `initApp()` extraído para teste; `tests/test_plugin.py` `OnboardingGuardTests` (3 cenários) e suíte completa com 204 testes OK (3 skipped); `site/index.html` regenerado (publicação no Cloudflare Pages pendente de token no ambiente) |
| 41 | **Configurações: MCPs localizados/cadastrados com aparência de diretório de plugins (sem CSS externo)** | `src/antigravity_plugin/ui.html`: seção `#st-mcps-shell`/`#st-mcps-body` via `renderSettingsMcpsShell`, `loadSettingsMcps`, `renderSettingsMcps`, `setSettingsMcpsKind`, `onSettingsMcpsQuery`, `settingsMcpInitials`, `settingsMcpVendor`; cards em `.agents-grid` com `.agent-card`/`.agent-body`/`.agent-logo-fallback`/`.agent-desc`/`.agent-vendor`, nome, explicação, tipo, "Por <fonte>", link `target="_blank" rel="noopener noreferrer"` e bloqueio de URL não `http(s)`; busca com debounce de 350 ms, filtros Todos/Clientes/Servidores, contagem 10.000 em pt-BR, estados de erro/catálogo ausente/vazio e atalho para a aba MCPs; `SettingsMcpsDirectoryTests` (7 OK) em `tests/test_plugin.py`; `site/index.html` regenerado |
| 42 | **Envio real de e-mail dos relatórios validado de ponta a ponta** | Credenciais Gmail fornecidas pelo usuário e gravadas apenas em `nao_enviar_para_github/smtp.env` (pasta ignorada pelo Git, nunca exibidas nem commitadas); `POST /api/auth/email/request` enviou código de 8 dígitos (recebido na caixa de entrada), `POST /api/auth/email/verify` autenticou a sessão com cookie `HttpOnly` e token de proteção contra falsificação de requisição, e `POST /api/reports/submit` devolveu sucesso com o e-mail `[NOVO RELATÓRIO] - Geral` confirmado no Gmail |

---

## Pendências (1)

| # | Item | Situação | Próximo passo |
|---|---|---|---|
| 1 | **Aplicar a correção do instalador na instalação real** | `%LOCALAPPDATA%\Programs\antigravity-plugin-canalqb` ainda contém `src\src\antigravity_plugin` aninhado e o tray antigo - causa do `No module named antigravity_plugin`. Depende de ação do usuário (o instalador encerra processos do plugin em uso) | Com confirmação do usuário, rodar `powershell -ExecutionPolicy Bypass -File .\install\INSTALADOR.ps1 -Repair -NoDeps` e validar o serviço, o tray e `/v1/models` |

Nota: `op.bat` segue não rastreado pelo Git e só será commitado com confirmação explícita do usuário.
