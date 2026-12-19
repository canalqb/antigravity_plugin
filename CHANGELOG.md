# Changelog — Antigravity plugin canalqb

Todas as mudanças relevantes do projeto são registradas aqui.
Formato baseado em Keep a Changelog; versão em `VERSION` (fonte única).

## [1.0.0] — 19/12/2026

### Adicionado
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
