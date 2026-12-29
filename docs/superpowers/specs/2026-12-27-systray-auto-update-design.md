# Atualizacao automatica em segundo plano na bandeja (systray)

Data: 2026-12-27

## Intencao e por que

A bandeja do Antigravity plugin canalqb deve reconhecer quando ha uma nova versao publicada no GitHub
(`canalqb/antigravity_plugin`, branch `main`), aplicar essa atualizacao sozinha em segundo plano e,
ao final, pedir ao usuario apenas que reinicie o plugin para passar a usar a nova versao.

Hoje a bandeja verifica o GitHub a cada 6 horas e, quando encontra atualizacao, abre uma janela modal
de progresso (`Show-UpdateModal`) que trava a interface enquanto baixa e aplica os arquivos. Ao final
o proprio fluxo reinicia servico e bandeja sem perguntar. Alem disso, o atualizador copia arquivos sem
registrar que a instalacao ficou pendente de reinicio, nao impede duas atualizacoes simultaneas, nao
limpa arquivos obsoletos de versoes antigas e pode competir com o inicio do servidor da interface
durante a copia. O pedido e que a deteccao e a aplicacao ocorram sem janela e sem interromper o uso;
somente o reinicio final depende do usuario.

## Objetivos

- Verificar atualizacoes do GitHub periodicamente (ao iniciar e a cada 30 minutos) sem bloquear a
  interface da bandeja e sem janelas modais.
- Aplicar a atualizacao em segundo plano com seguranca: baixar, validar, copiar apenas os diretorios e
  arquivos gerenciados, limpar arquivos obsoletos rastreados e registrar o estado da atualizacao.
- Quando a atualizacao tiver sido aplicada, exibir uma unica notificacao por versao e um item de menu
  "Reiniciar para atualizar"; o clique (no item ou no balao) reinicia servico, servidor da interface e
  bandeja para carregar o codigo novo.
- Falhas de rede ou de copia em segundo plano sao silenciosas para o usuario (apenas registro em log) e
  tentadas de novo no proximo ciclo; acoes manuais continuam mostrando o resultado em balao.
- Estado de atualizacao persistente entre reinicios da bandeja (`update_state.json`).

## Nao objetivos

- Reiniciar automaticamente o plugin/servico sem acao do usuario (a abordagem escolhida pede o reinicio).
- Atualizar o repositorio local de desenvolvimento, o site ou catalogos de MCPs (o `sync` de catalogos
  continua sendo um fluxo separado).
- Mudar os endpoints do gateway `/v1`, os provedores, as integracoes de agentes ou a interface web.
- Suportar outros canais/branches alem de `main` do GitHub.
- Instalar Python, Node ou dependencias do sistema.

## Anti-objetivos (o que seria falha)

- Abrir janela/modal ou congelar a bandeja durante a verificacao, download ou copia.
- Interromper o gateway, o servidor da interface ou a bandeja durante a aplicacao em segundo plano.
- Deixar a instalacao parcialmente copiada com o marcador ja avancado para o commit novo (perder a
  atualizacao para sempre).
- Apagar arquivos do usuario ou pastas nao gerenciadas dentro da instalacao.
- Mostrar o balao de atualizacao repetidamente a cada ciclo para o mesmo commit.
- Reiniciar o plugin sem o usuario ter clicado em reiniciar.

## Restricoes

- Windows, PowerShell 5.1 (arquivos `.ps1` com BOM UTF-8; strings visiveis em pt-BR, mantendo o padrao
  sem acentos usado na bandeja).
- O servidor da interface pode estar em execucao com o diretorio de trabalho em `<InstallDir>\src` ou
  em `<InstallDir>`. No Windows nao e possivel remover/mover um diretorio que e diretorio de trabalho
  de um processo, entao a aplicacao em segundo plano deve substituir arquivos dentro das pastas
  existentes, sem mover nem remover `src`, `tray`, `assets` ou `install`.
- Apenas `src`, `tray`, `assets`, `install` e `VERSION`, `README.md`, `LEIA-ME.txt`, `CHANGELOG.md`,
  `LICENSE` sao gerenciados pelo atualizador (mesma lista de `COPY_DIRS`/`COPY_FILES`).
- Nenhum segredo, token ou chave deve aparecer em logs, estado ou interface.
- Testes somente em diretorios controlados/temporarios; sem chamadas reais ao GitHub nos testes.

## Abordagens consideradas

1. **Aplicar em segundo plano e so pedir reinicio (escolhida pelo usuario)**: a bandeja baixa e aplica
   os arquivos silenciosamente; ao final mostra balao e item de menu "Reiniciar para atualizar". Nao
   interrompe nada em execucao; o codigo novo passa a valer no proximo reinicio.
2. **Aplicar e reiniciar sozinho**: mesma deteccao e copia, mas a bandeja relanca servico e bandeja
   automaticamente. Mais fluido, porem pode derrubar requisicoes em andamento no gateway e reiniciar
   sem consentimento.
3. **Versoes lado a lado com launcher**: cada versao em `versions\<commit>` e um ponteiro para a ativa.
   Resolve bloqueios de arquivo e da rollback imediato, mas muda a estrutura da instalacao, o launcher
   e o instalador, com risco maior de regressao.

A abordagem 1 foi escolhida por atender ao pedido ("pedindo ao usuario apenas para reiniciar ao final")
sem interromper o uso e sem reestruturar a instalacao.

## Desenho

### Estado persistente (`%LOCALAPPDATA%\antigravity-plugin-canalqb\update_state.json`)

O arquivo de estado existente passa a ter:

- `commit`: ultimo commit aplicado (mantido).
- `previous_commit`: commit anterior (quando houver).
- `version`: versao lida do `VERSION` aplicado.
- `updated_at`: data/hora UTC da aplicacao.
- `pending_restart`: `true` apos aplicar arquivos em segundo plano; permanece ate o reinicio ser
  concluido (ou ate `update --mark-current`).
- `notified_commit`: ultimo commit para o qual a bandeja mostrou o balao "Reiniciar para atualizar"
  (evita notificar duas vezes o mesmo commit).
- `last_check_at` / `last_error`: opcionais, para observabilidade e diagnostico.

Arquivos auxiliares no mesmo diretorio de dados:

- `update_manifest.json`: lista dos caminhos relativos instalados pelo ultimo `apply_update` (usada para
  remover arquivos obsoletos com seguranca).
- `update_copy.lock`: trava de curva curta para a fase de copia (ver abaixo).

### `updater.py`

- `state()`: le o marcador e devolve o estado com `pending_restart` (bool) e campos publicos.
- `clear_pending_restart()`: zera `pending_restart` (chamado apos reinicio concluido ou quando o
  servidor e iniciado com o codigo novo).
- `mark_notified(commit)`: grava `notified_commit`.
- `apply_update(...)`:
  1. Adquire uma trava de processo (`update_run.lock` com PID/timestamp, recuperando trava obsoleta se o
     processo nao existir) para impedir duas atualizacoes simultaneas; se ocupada, devolve
     `{"ok": False, "busy": True, ...}` sem erro para a bandeja (apenas tenta no proximo ciclo).
  2. Verifica atualizacao (`check_update`); se nao ha novidade e `force` e falso, devolve
     `updated: False` como hoje.
  3. Baixa o ZIP e extrai em diretorio temporario, validando `src/antigravity_plugin/__main__.py` antes
     de tocar na instalacao.
  4. Adquire `update_copy.lock` apenas durante a copia (curta); se ocupada, aguarda brevemente ou
     devolve `busy`.
  5. Copia arquivos gerenciados para dentro das pastas existentes (arquivo por arquivo, sem mover nem
     remover diretorios), ignorando `__pycache__`, `.git`, `node_modules`, `.pyc` como hoje. Arquivos
     bloqueados geram erro claro (com atraso/retentativa curta); nesse caso o marcador NAO e avancado e
     a proxima execucao tenta de novo.
  6. Remove arquivos obsoletos: caminhos presentes em `update_manifest.json` e ausentes da nova versao
     sao apagados (melhor esforco; falhas de arquivo bloqueado viram avisos). Arquivos nao rastreados no
     manifesto nunca sao apagados. Grava o novo manifesto.
  7. Executa `init` do plugin (`_run_init`); `init_code != 0` nao desfaz a copia, mas e registrado em
     `warnings`/`init_code` no resultado e no log.
  8. Grava o marcador somente apos a copia bem-sucedida: `commit`, `previous_commit`, `version`,
     `updated_at`, `pending_restart: true`.
  9. Devolve `{"ok": True, "updated": True, "commit": ..., "pending_restart": True, "warnings": [...]}`.
- `ensure_server` em `server.py`: antes de lancar um novo servidor da interface, se `update_copy.lock`
  estiver ativo, aguarda sua liberacao (limite curto) para nao subir no meio da copia; ao iniciar com
  sucesso um novo processo, chama `updater.clear_pending_restart()` (o servidor novo ja carregou o
  codigo novo).

### CLI (`antigravity_plugin update`)

Flags adicionais (mantendo `--check`, `--mark-current`, `--force`, `--progress-file`, `--json`):

- `--state`: imprime o estado de atualizacao (marcador) em JSON.
- `--clear-pending`: limpa `pending_restart` (usado pela rotina de reinicio e pelo `ensure_server`).
- `--mark-notified <commit>`: registra que a bandeja ja notificou aquele commit.

`--mark-current` tambem limpa `pending_restart`.

### Bandeja (`tray/antigravity_tray.ps1` + `tray/update_helpers.ps1`)

- O modal `Show-UpdateModal` deixa de ser usado; a bandeja nao bloqueia a interface para atualizar.
- Funcoes auxiliares em `tray/update_helpers.ps1` (dot-sourced pela bandeja e testaveis isoladamente):
  leitura tolerante do `update_state.json`, teste de atualizacao pendente, calculo do intervalo,
  execucao assincrona do processo de atualizacao sem janela, deduplicacao de notificacao e montagem dos
  argumentos de reinicio.
- Verificacao em segundo plano:
  - Ao iniciar, agenda a primeira checagem para ~20 s depois; depois a cada 30 minutos (constante
    `UpdateIntervalMinutes = 30`, podendo ser ajustada por variavel de ambiente
    `ANTIGRAVITY_UPDATE_INTERVAL_MINUTES`, minimo 5).
  - A checagem + aplicacao roda em um unico processo Python oculto
    (`python -m antigravity_plugin update --json --progress-file <arquivo>`), com leitura assincrona de
    saida/erro; a interface da bandeja continua respondendo (timer de 1 s apenas verifica se o processo
    terminou).
  - Enquanto ha atualizacao em andamento, novos ciclos e o item manual sao ignorados/avisados; ao
    terminar, agenda o proximo ciclo.
  - Se o resultado for `busy`, apenas tenta de novo no proximo ciclo.
  - Se aplicou (`updated: true`): registra em log, atualiza o item de menu "Reiniciar para atualizar
    (commit curto)" e, se `notified_commit` ainda nao e esse commit, mostra um balao
    "Atualizacao pronta. Clique para reiniciar ou use o menu do icone." e chama
    `update --mark-notified <commit>`.
  - Falha em segundo plano: apenas grava em `tray.log`; sem balao.
- Item de menu:
  - Novo item `Reiniciar para atualizar`, oculto por padrao, visivel quando `pending_restart` e verdadeiro
    (inclusive ao abrir a bandeja com estado pendente). Clique chama `Invoke-RestartForUpdate`.
  - Item existente "Atualizar sistema agora (GitHub)" passa a usar o mesmo fluxo silencioso, mas mostra
    baloes de inicio/resultado/erro por ser acao manual.
  - Clique no balao de atualizacao (quando pendente) tambem inicia o reinicio; demais baloes continuam
    abrindo notificacoes.
- Reinicio (`tray/restart_for_update.ps1`, executado oculto):
  1. A bandeja grava que vai reiniciar, lanca o auxiliar oculto passando `-WaitPid <PID atual>` e encerra
     a si mesma (libera o mutex de instancia unica).
  2. O auxiliar aguarda o PID antigo terminar (limite de seguranca), encerra o servidor da interface
     `antigravity_plugin serve`, executa `service restart --json` e `ensure-server` com
     `PYTHONPATH=<AppRoot>\src` e cwd `<AppRoot>`.
  3. Depois que o servidor novo responde, chama `update --clear-pending --json`, registra em log e
     relanca a bandeja via `tray\launch_tray.vbs`.
  4. Em qualquer falha, grava em log e ainda tenta relancar a bandeja; se nao conseguir limpar o
     pendente, o item "Reiniciar para atualizar" continua visivel para nova tentativa.

### Fluxo resumido

```
Bandeja inicia -> le update_state.json (mostra "Reiniciar para atualizar" se pending_restart)
Timer (20s depois, depois a cada 30min)
  -> processo oculto: python -m antigravity_plugin update --json --progress-file ...
       -> check GitHub -> sem novidade: fim
       -> baixa/extrai valida -> trava copia -> copia arquivos -> limpa obsoletos do manifesto
       -> init -> grava marker (commit novo, pending_restart=true)
  -> bandeja: menu "Reiniciar para atualizar" + 1 balao por commit
Usuario clica no item ou no balao
  -> auxiliar oculto para servidor antigo, service restart, ensure-server, limpa pending, relanca bandeja
  -> bandeja nova ja roda o codigo novo
```

## Decisoes tomadas (para o construtor seguir)

- Intervalo padrao de 30 minutos; primeira checagem ~20 s apos iniciar; minimo 5 minutos via ambiente.
- Sem modal de progresso em nenhum caso; acao manual usa baloes.
- Notificacao uma vez por commit via `notified_commit`.
- Reinicio somente por acao explicita do usuario (item de menu ou clique no balao).
- O estado `pending_restart` e limpo pelo auxiliar de reinicio e tambem por `ensure_server` quando este
  inicia um processo novo; se o usuario apenas reiniciar o Windows, o servidor novo limpa o pendente.
- Copia em segundo plano arquivo por arquivo (nunca mover/remover as pastas gerenciadas).
- Remocao de obsoletos apenas para caminhos do manifesto anterior.
- `init` e chamado apos a copia; falha no `init` e registrada como aviso, sem desfazer a copia.
- Testes: `tests/test_updater_background.py` (unittest Python com ZIP local e diretorio de dados
  temporario, sem rede) e `tests/test_tray_update.py` (parse dos `.ps1` e testes de comportamento das
  funcoes auxiliares em diretorio controlado).

## O que fica a cargo do construtor

- Nomes exatos de funcoes auxiliares, formato interno dos arquivos de trava/manifesto e assinaturas
  internas, desde que o contrato acima seja respeitado.
- Estrategia de leitura assincrona do processo Python na bandeja (desde que a UI nao congele).
- Detalhes de retentativa curta para arquivos bloqueados e formato das mensagens de log.
- Estrutura dos testes e mocks (sem chamadas reais ao GitHub).
