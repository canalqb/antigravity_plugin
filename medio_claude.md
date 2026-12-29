> **FIRST-LINE RULE — anything generated from this file (functions, code, comments, log messages, UI text and any other written artifact) MUST be 100% in Brazilian Portuguese (pt-BR).**

# Implementation Plan — Antigravity plugin canalqb (pending work)

- Date: 2026-12-27
- Repository: `C:\Users\Qb\Desktop\abc` (branch `main`, `HEAD` = `origin/main` = `cd7ba35`, `VERSION` = `1.2.1`)
- Scope: plan only. No source file, document or configuration was changed. This file is the only output.
- Source of truth: `PENDENCIAS.md` (re-read at 2026-12-27 14:18; body lists **34 done / 5 pending**).

---

## 1. What was scanned (all `.txt` and `.md` files found)

| File | Role in this plan |
|---|---|
| `PENDENCIAS.md` | Primary list of pending items (5 open). Note: its summary table is stale (says 32 done / 6 pending / 38 total) while the body shows 34 done / 5 pending — see §2. |
| `docs/superpowers/specs/2026-12-27-systray-auto-update-design.md` | Approved design contract for the background systray updater (WP4). File is untracked in git. |
| `docs/PORTABILIDADE_LINUX.md` | Linux blockers and acceptance notes (WP5). |
| `nao_enviar_para_github/opencode-linux.md`, `nao_enviar_para_github/instalacao.md` | Earlier Linux/Termux proposals; already validated and summarised in `docs/PORTABILIDADE_LINUX.md`. No new items. |
| `nao_enviar_para_github/LEIA-ME.txt` | Warning that this folder holds secrets and must never be versioned. Nothing from it may be copied into code, logs, docs or commits. |
| `nao_enviar_para_github/implementacao.txt`, `nao_enviar_para_github/plano_implementacao_gerenciador_modelos_hermes.txt` | Historical requirements/spec notes (and credentials). No open item beyond `PENDENCIAS.md`; do not quote or commit. |
| `README.md`, `LEIA-ME.txt`, `DOCUMENTACAO_COMPLETA.md`, `CHANGELOG.md` | Describe shipped behaviour (v1.2.1) and how to run tests. Updated only when a work package is delivered (§7). |
| `AVALIACAO_CORTEX.md` | Decision record: Cortex project is **not** adopted. No follow-up. |
| `KIMI-NVIDIA.md`, `KIMI-TOKENROUTER.md`, `post/post-antigravity-plugin-...md` | Reference/announcement material. No pending items. |
| `site/ads.txt`, `site/robots.txt` | Static site files. Out of scope. |

Repository state observed (read-only): working tree shows 18 modified files that are **CRLF-only** differences (`git diff --ignore-cr-at-eol` is empty) and two untracked items: `docs/superpowers/` and `op.bat`. `op.bat` must remain uncommitted unless the user explicitly asks (per `PENDENCIAS.md`).

---

## 2. Pending-work overview

| WP | Pending item (from `PENDENCIAS.md` #) | Type | Priority | Est. effort | Needs user approval before start? |
|---|---|---|---|---|---|
| WP1 | #1 Real e-mail delivery for reports (SMTP) | Operational | High | 15 min | Yes — user supplies Gmail address + app password |
| WP2 | #2 Apply the installer fix to the real installation | Operational | High | 15–30 min | Yes — stops running plugin processes |
| WP3 | #3 Antigravity list rule: models without an access token cannot stay listed | Code | High | 0.5–1 day | No (code only; applying to the live `custom_models.json` happens via the normal UI/CLI after tests pass) |
| WP4 | #4 Background auto-update in the systray (Approach 1) | Code | Medium | 2–3 days | Yes — spec says “awaiting explicit approval” |
| WP5 | #5 Linux portability (optional) | Code | Low (optional) | 1–2 days | Yes — explicitly optional |

Documentation fix (no code): correct the `PENDENCIAS.md` summary table to match the body (34/5/39) and remove the stale sentence “há commits locais ainda não enviados ao `origin/main`” (local `main` equals `origin/main`).

Suggested order: WP1 → WP2 (both unblock observable behaviour today, no code) → WP3 (small, high value) → WP4 (large, spec-driven) → WP5 (optional).

---

## 3. WP1 — Real e-mail delivery for reports (SMTP)

**Current state:** code is complete and tested with a mocked SMTP (`src/antigravity_plugin/user_reports.py`: `configure_smtp`, `smtp_status`, `send_email`; CLI `smtp` at `cli.py:202`; parser at `cli.py:380`). No credentials exist in the environment, in `nao_enviar_para_github/smtp.env` (file absent) or in git.

**Steps (operational, no code change expected):**
1. Create a Gmail app password for the sender account (Google Account → Security → App passwords).
2. From the installed plugin or repo root, run:
   `python -m antigravity_plugin smtp` and type the Gmail address + app password (input hidden).
   Alternative: create `nao_enviar_para_github/smtp.env` (already git-ignored) with `EMAIL_USER=...` and `EMAIL_PASSWORD=...`, or export the same variables.
3. Confirm with `python -m antigravity_plugin smtp --status --json` → `configured: true`, `source` = `armazenamento protegido` (DPAPI) / `arquivo local` / `ambiente`.
4. Trigger a real test through the UI **Configurações → Reportar problema ou enviar sugestão**: request the 8-digit code, receive it, submit a short report, confirm the e-mail arrives at the sender inbox with subject `[NOVO RELATÓRIO] - [ABA SELECIONADA]`.
5. Check logs contain no address/password (only error class names such as `SMTPAuthenticationError`).

**Acceptance:** real e-mail received end-to-end; `smtp --status` reports configured; no secret appears in logs, DB plaintext, git status or `CHANGELOG`/`README`.
**Rollback:** `python -m antigravity_plugin smtp --clear`.

---

## 4. WP2 — Apply the installer fix to the real installation

**Current state:** `install/install_helpers.ps1` (`Get-PluginProcessIds`, `Stop-PluginProcesses`, `Sync-PluginDirectories`) and `install/INSTALADOR.ps1` are fixed and covered by `tests/test_installer.py`, but the real installation `%LOCALAPPDATA%\Programs\antigravity-plugin-canalqb` still has the nested `src\src\antigravity_plugin` and an old tray (root cause of `No module named antigravity_plugin` in `tray.log`).

**Steps (require explicit user confirmation because running processes are stopped):**
1. Confirm with the user; close Antigravity IDE.
2. Run, from the repo root:
   `powershell -ExecutionPolicy Bypass -File .\install\INSTALADOR.ps1 -Repair -NoDeps`
   (`-Repair` rebuilds the addon and re-applies `ide.mjs apply`; `-NoDeps` skips winget checks. If npm rebuild is undesired, run without `-Repair` only if the addon is already built — the copy step always calls `Sync-PluginDirectories`.)
3. Validate after completion:
   - `Test-Path "$env:LOCALAPPDATA\Programs\antigravity-plugin-canalqb\src\src"` → `False`
   - `Test-Path "$env:LOCALAPPDATA\Programs\antigravity-plugin-canalqb\src\antigravity_plugin\__main__.py"` → `True`
   - `Get-Content "$env:LOCALAPPDATA\Programs\antigravity-plugin-canalqb\VERSION"` → `1.2.1`
   - tray process running and `tray.log` has no new `No module named antigravity_plugin`
   - `Invoke-WebRequest http://127.0.0.1:50998/v1/models` → HTTP 200
   - `python -m antigravity_plugin status --json` → service up, expected ports (50998 web, 50999 proxy)
4. Update `PENDENCIAS.md` (move item to done, fix the summary table as in §2).

**Acceptance:** no nested folder; tray and `/v1/models` healthy after a Windows reboot/login too.
**Rollback:** re-run the same installer with the previous source folder; `Sync-PluginDirectories` keeps `.sync-old-*` backups only during the run, so keep the git archive of `main` handy.

---

## 5. WP3 — Antigravity list rule: models without an access token cannot stay listed

### 5.1 Problem statement (verified in code)

- `providers.list_antigravity_models_state()` (`providers.py:1786`) marks `provider_has_credential` from `credentials.enabled=1` only (does not require a non-empty secret) and in curated mode sets `effective_in_antigravity = chat_compatible AND (show_in_antigravity OR in_antigravity_file)` — no credential check at all (lines ~1826–1834).
- `proxy_manager._build_addon_model_list()` (`proxy_manager.py:204`) has a bypass: when a provider has no secret and `auth_type != 'none'`, it still exports models with `tested=1 AND test_status='ok'` (`tokenless_tested_only`, lines ~234–238, 299–316) with `apiKey: "none"` and `allowUnauthorized: true`.
- `proxy_manager.sync_antigravity_models_from_file()` (`proxy_manager.py:485`) imports every entry of `custom_models.json` into the DB (creating providers with `auth_type='none'` when `allowUnauthorized` is true, line ~519) and marks `show_in_antigravity=1`, so stale tokenless entries survive and reappear.
- UI `renderAntigravityModels()` (`ui.html:1181`): any selected model not literally in the file gets the badge `aguardando token` (lines 1188–1192), and the “available” pane lists models regardless of credential; the model can be added even with no token.

### 5.2 Rule to implement (single source of truth)

Define once, in `providers.py`, a helper — e.g. `provider_has_active_credential(provider_id)` / SQL fragment — with this meaning:

```
has_access_token(provider) := lower(auth_type) == 'none'                       # genuinely tokenless (e.g. Ollama, local)
                           OR EXISTS credential WHERE provider_id = provider.id
                                 AND enabled = 1 AND COALESCE(secret,'') <> ''
                                 AND secret decrypts (security.unprotect) without error
```

Eligibility for the Antigravity list:

```
eligible(model) := chat_compatible
              AND provider.enabled = 1
              AND provider.base_url non-empty
              AND model.enabled = 1 AND availability_status != 'unavailable'
              AND model_configurations.enabled != 0
              AND has_access_token(provider)
```

- `auth_type='none'` providers (and anything explicitly declared as not needing a token) remain allowed.
- The `tokenless_tested_only` bypass is **removed**: a provider whose `auth_type != 'none'` with zero active credentials exports nothing, regardless of `tested/test_status`. If the owner wants a public model, the provider must be declared `auth_type='none'`.

### 5.3 Code changes

1. **`providers.py`**
   - Add `has_access_token` helper and use it in `list_antigravity_models_state()` for `provider_has_credential` (replace the `cred_provs` set that ignores empty secrets), and add a new public flag on each model, e.g. `provider_has_access_token` (bool) and `blocked_reason` (`"sem_token"` when ineligible for lack of credential).
   - Curated mode: `effective_in_antigravity = chat_compatible AND has_access_token AND (show_in_antigravity OR in_antigravity_file)`. A model present in `custom_models.json` but from a tokenless provider must show `in_antigravity_file=true` **and** `effective_in_antigravity=false` with reason `sem_token`.
   - Non-curated mode: add `has_access_token` to the `effective_in_ag` expression (currently only checks `has_cred`).
   - `set_antigravity_models(ids, show=True)`: reject ids whose provider has no access token; return `{"ok": true, "updated": n, "skipped": [ids...]}` (or `ok:false, error:"sem_token"` when all are rejected). Do not flip `show_in_antigravity` for rejected ids.
   - `enable_free_models_in_antigravity(...)`: already filters by enabled credential; switch to `has_access_token` (require non-empty secret).
   - `detail_antigravity_model`-style listing used by the UI: expose the same flags.

2. **`proxy_manager.py`**
   - `_build_addon_model_list()`: drop `tokenless_tested_only`, `tokenless_clause`, `allowUnauthorized` for tokenless providers. For each provider: `secret = unprotect(pick_credential(...)['secret'])`; if `not auth_none and not secret` → `continue` (skip provider entirely, count skipped for diagnostics). Keep relay logic (`cred_count >= 2`), keep `apiKey: "none"` only for `auth_none` or relay.
   - `write_addon_models()`: unchanged signature; return extra `skipped_no_token` count. When the addon is not ready, still return the same shape.
   - `sync_antigravity_models_from_file()`: before importing/marking entries, resolve the provider and require `has_access_token`; skip entries whose provider has no token (do not import, do not set `show_in_antigravity`). For entries that already exist in DB under a tokenless provider, do not count them in `matched_ids`.
   - Optional cleanup helper (idempotent, used by `write_addon_models` or a CLI command): remove from the in-memory list only; never delete DB rows or user selections.

3. **`ui.html` (and regenerate `site/index.html` via `python scripts\build_site.py`)**
   - `renderAntigravityModels()`: three badge states instead of two — `no Antigravity` (in file and effective), `aguardando token` only when `provider_has_access_token === false`, and a new one for selected-but-blocked, e.g. `sem token — fora da lista`. `data-search` text must match the same labels.
   - `available` list: only models with `provider_has_access_token` (so the “add” arrow cannot be used on blocked models). Show a disabled row or hide them; search text should say `sem token`.
   - `agAddModel` / `agMutateModel`: on `skipped` in the response, show a toast like `"Modelo não adicionado: fornecedor sem token ativo."` and do not hide the row.
   - Keep pt-BR strings with accents in `ui.html` (existing convention) and no-accent ASCII in `.ps1`.

4. **`server.py`**: no route changes expected; `/api/antigravity-models/add` already calls `set_antigravity_models` and returns `addon_write`. Make sure the new `skipped` field is returned by the JSON response (it is, if `set_antigravity_models` includes it).

### 5.4 Tests (RED first)

Add to `tests/test_plugin.py` a class `AntigravityTokenRuleTests(PluginTestBase)` covering:
- provider `auth_type='bearer'` with **no** credential: `list_antigravity_models_state()` → `provider_has_access_token False`, `effective_in_antigravity False`, `blocked_reason == "sem_token"`, even if `show_in_antigravity=1` and `in_antigravity_file` simulated.
- credential with `enabled=1` and empty secret → still blocked.
- credential with `enabled=1`, valid secret → allowed; disabled credential → blocked again.
- `auth_type='none'` provider → allowed with no credential.
- `_build_addon_model_list()` excludes models from tokenless providers (including the old `tested=1, test_status='ok'` case that must now be excluded); includes `auth_type='none'`.
- `set_antigravity_models([id], True)` on tokenless provider → `updated == 0`, id in `skipped`, DB unchanged.
- `sync_antigravity_models_from_file()` with a `custom_models.json` containing a tokenless provider entry → not imported, `matched_ids` excludes it.
- UI regression in the style of `tests/test_tray.py` (Node execution of the rendering snippet, same pattern as the `explainNotif` test): selected tokenless model renders the “sem token” badge and not `no Antigravity`.

Run `python -m unittest discover -s tests -v`; the new tests must fail before the fix and pass after; no existing test may regress (current count: 155 `test_*` functions across 10 files).

### 5.5 Acceptance
- With a provider that has no active token: it never appears in `custom_models.json` after `write-addon`/apply, never counts in `selected_count`, and the UI offers no way to add it.
- With `auth_type='none'` (Ollama/local) behaviour is unchanged.
- After a real run on the user's machine, `aimlapi/ergo-1.0-uncensored` (or any similar tokenless model) leaves the list; when the user adds a token to that provider, the previously curated model becomes eligible again (selection preserved, no data loss).
- Update `CHANGELOG.md`, `README.md` notes, `PENDENCIAS.md` when shipped.

---

## 6. WP4 — Background auto-update in the systray (Approach 1)

**Contract:** `docs/superpowers/specs/2026-12-27-systray-auto-update-design.md` (read-only here; untracked — commit it together with the implementation). Requires explicit user approval before starting.

### 6.1 Current code baseline (verified)
- `updater.py`: `check_update()` (100), `mark_current()` (119), `_copy_tree()` (143), `_run_init()` (149), `apply_update(progress_file, force)` (165). No locks, no manifest, no `pending_restart`, no `state/clear_pending_restart/mark_notified`.
- `cli.py`: `cmd_update` (57) handles only `--mark-current`, `--check`, default apply; parser at 386 has `--force`, `--progress-file`, `--json`.
- `server.ensure_server()` (1173) spawns `serve` without waiting for a copy lock and without clearing pending state.
- `tray/antigravity_tray.ps1`: `Show-UpdateModal` (361), `Invoke-UpdateFlow` (392, shows modal, auto-restarts service and tray at 428–456), menu item `Atualizar sistema agora (GitHub)` (545–548), balloon click always opens notifications (607), 6-hour timer (633–647).
- No `tray/update_helpers.ps1`, no `tray/restart_for_update.ps1`, no `tests/test_updater_background.py`, no `tests/test_tray_update.py`.

### 6.2 Implementation steps (tests first)

**Step A — Python tests (`tests/test_updater_background.py`, unittest, local ZIP + temp data dir, no network).** Cover: `state()` defaults; busy lock (second concurrent `apply_update` returns `{"ok": false, "busy": true}`); stale lock recovery when PID is dead; copy failure leaves marker untouched; success writes `commit`, `previous_commit`, `version`, `updated_at`, `pending_restart: true`, manifest; obsolete files from previous manifest are removed and files not in manifest are kept; `init` failure produces `warnings`/`init_code != 0` but marker is still written; `--mark-current` clears `pending_restart`; `--mark-notified <sha>` writes `notified_commit`; `--state` prints JSON; `--clear-pending` clears the flag; `ensure_server` waits for `update_copy.lock` and calls `clear_pending_restart()` after a successful spawn (mock `subprocess.Popen`/`is_serving`).

**Step B — `updater.py`.**
- Add `state()`, `clear_pending_restart()`, `mark_notified(commit)`, lock helpers (`update_run.lock` with PID + timestamp, stale recovery; `update_copy.lock` short-lived), manifest `update_manifest.json` in `paths.data_dir()`.
- Rework `apply_update(...)` in the exact order of the spec §`updater.py`: run lock → `check_update` → download + extract + validate `src/antigravity_plugin/__main__.py` → copy lock → file-by-file copy into existing folders (never move/remove `src`, `tray`, `assets`, `install`; ignore `__pycache__`, `.git`, `node_modules`, `.pyc`; short retry on locked files) → remove obsolete paths listed in the previous manifest → `_run_init` (failure = warning) → write marker with `pending_restart: true` → return `{"ok": true, "updated": true, "commit": ..., "pending_restart": true, "warnings": [...]}`. Busy returns `{"ok": false, "busy": true, ...}` without error text for the tray.
- Keep `check_update` / `mark_current` return shapes; `mark_current` also clears `pending_restart`; record `last_check_at`/`last_error` as best effort.

**Step C — `cli.py`.** In `cmd_update`, handle new flags in priority order: `--mark-current`, `--state`, `--clear-pending`, `--mark-notified <commit>`, `--check`, default apply. Add arguments to the `update` subparser (386). Keep `--json`.

**Step D — `server.py` `ensure_server()`.** Before spawning, if `update_copy.lock` is active wait (bounded, e.g. ≤ 15 s) for it to release; after the new process responds, call `updater.clear_pending_restart()`.

**Step E — `tray/update_helpers.ps1` (new, UTF-8 with BOM, ASCII-only strings).** Dot-sourced by the tray. Functions: tolerant read of `update_state.json` (`Test-UpdatePending`, `Get-UpdateState`), interval calculation (`Get-UpdateIntervalMinutes`: env `ANTIGRAVITY_UPDATE_INTERVAL_MINUTES`, min 5, default 30), start hidden async updater process (`Start-UpdateCheckAsync` → returns a Process plus a completion poll function), notification de-duplication against `notified_commit`, argument builder for the restart helper.

**Step F — `tray/antigravity_tray.ps1`.**
- Stop using `Show-UpdateModal` (keep the function unused or remove it; do not show any modal for updates).
- Add menu item `Reiniciar para atualizar` hidden by default, visible when `pending_restart` is true (also on startup), click → `Invoke-RestartForUpdate`.
- Replace the 6-hour check timer with: first check ~20 s after start, then every `UpdateIntervalMinutes`; run `python -m antigravity_plugin update --json --progress-file <file>` as one hidden process; a 1 s WinForms timer only polls `HasExited` (UI stays responsive); while a check runs, skip new cycles and manual item; log-only on background failure; on `updated: true` show one balloon per commit (“Atualizacao pronta. Clique para reiniciar ou use o menu do icone.”) and call `update --mark-notified <commit>`.
- Manual item `Atualizar sistema agora (GitHub)` uses the same silent flow but shows start/result/error balloons.
- Balloon click: if an update is pending, call `Invoke-RestartForUpdate`; otherwise keep current behaviour (`Open-Ui -Page 'notifications'`).
- `Invoke-RestartForUpdate`: launch `tray\restart_for_update.ps1` hidden with `-WaitPid <PID>`, then exit the tray (releases the single-instance mutex).

**Step G — `tray/restart_for_update.ps1` (new, hidden helper).** Per spec §Reinicio: wait for old PID (bounded) → stop `antigravity_plugin serve` → `service restart --json` → `ensure-server` with `PYTHONPATH=<AppRoot>\src`, cwd `<AppRoot>` → when server responds, `update --clear-pending --json`, log, relaunch `tray\launch_tray.vbs`. On any failure: log, still try to relaunch the tray; if pending was not cleared the menu item stays visible for a retry.

**Step H — PowerShell tests (`tests/test_tray_update.py`, same pattern as `tests/test_tray.py`: parse `.ps1` AST, extract functions, run in controlled temp dir).** Cover helper behaviour: tolerant JSON parsing, pending detection, interval clamp (env 1 → 5, default 30), de-dup, argument list for restart; assert the tray source no longer calls `Show-UpdateModal` in the update path and contains the new menu label.

**Step I — Tracker/docs.** Commit `docs/superpowers/specs/...` (currently untracked); update `PENDENCIAS.md`, `CHANGELOG.md`, `README.md` (notes for next version; bump `VERSION` only when the user asks for a release).

### 6.3 Anti-goals (must not happen)
- No modal or frozen tray during check/download/copy; no stopping the gateway, UI server or tray during background apply; never advance the marker after a partial copy; never delete files not in the manifest; never show the same balloon twice for one commit; never restart without the user clicking.

### 6.4 Acceptance
- `python -m unittest discover -s tests -v` green including the two new files; manual test with a temporary `ANTIGRAVITY_UPDATE_TARGET` install dir: publish a new commit → tray applies silently → one balloon → menu item appears → click restarts service/server/tray and `pending_restart` becomes false.

---

## 7. WP5 — Linux portability (optional)

Guide: `docs/PORTABILIDADE_LINUX.md` §“Bloqueios reais”. Only the core/gateway must work on Linux; tray, installer and Antigravity IDE integration stay Windows-only.

| Order | File | Change | Test to add (RED first) |
|---|---|---|---|
| 1 | `security.py` | Make `ctypes.wintypes` and `_DATA_BLOB` lazy (import only inside `protect/unprotect` when `os.name == 'nt'`). Never fall back to `b64:` for new secrets. Pick a strong backend: (a) OS SecretService/keyring if available; (b) local master-key file in `paths.data_dir()` with mode 0600 and authenticated encryption if a crypto library is importable; (c) otherwise `protect()` raises a clear error and callers surface “proteção indisponível neste sistema” instead of silently storing obfuscated tokens. Keep DPAPI as-is on Windows and keep reading legacy `b64:` values. | `tests/test_linux_portability.py`: with `os.name`/`_dpapi_available` patched to non-Windows, module imports cleanly, `is_protected`/roundtrip on the chosen backend, no new `b64:` output, error path returns a typed error |
| 2 | `startup.py` | `_winreg()` failures (`ModuleNotFoundError`) must be caught as “unsupported”: `is_startup_enabled()` → `False`, `set_startup()` → `{"ok": False, "enabled": False, "message": ...}`, `read_uninstall_info()` → `{}`. | same file: patch `_winreg` to raise `ModuleNotFoundError` and assert those results |
| 3 | `paths.py` | When not Windows and `ANTIGRAVITY_PLUGIN_DATA_DIR` is unset, use XDG: `$XDG_DATA_HOME or ~/.local/share` + `/antigravity-plugin-canalqb`; `default_install_dir()` likewise stays out of `~/AppData/Local`. Windows path unchanged. | patch `os.name`/remove env and assert XDG path used |
| 4 | `proxy_manager.start_tray()` | No-op outside Windows: return `{"ok": False, "running": False, "message": "systray suportado apenas no Windows"}` without searching `wscript.exe`. | patch non-Windows and assert no subprocess call |
| 5 | Docs | Update `docs/PORTABILIDADE_LINUX.md` (remove blockers once fixed) and `PENDENCIAS.md`. | — |

Note: the proposal mentions `keyring`/`cryptography`, which would break the “stdlib only” rule; the decision on which backend is acceptable belongs to the user before starting WP5.

---

## 8. Global definition of done (every code WP)

1. New tests written first and seen failing; full suite `python -m unittest discover -s tests -v` green.
2. `site/index.html` rebuilt with `python scripts\build_site.py` when `ui.html` changes.
3. Docs updated in the same commit: `CHANGELOG.md` (next version section), `README.md` “Notas de atualização” / `LEIA-ME.txt` when user-visible, `PENDENCIAS.md` (move item to done and fix the summary table).
4. `VERSION` bumped only on explicit release request; commit messages in the existing style.
5. No secret, token or full e-mail address in code, logs, docs, tests or commit history. Never commit `nao_enviar_para_github/` or `op.bat` without explicit confirmation.
6. Do not touch CRLF-only working-tree differences; stage only files actually changed.

---

## 9. Risks and open decisions for the user

- **WP1/WP2/WP4/WP5** need explicit user go-ahead (credentials, process shutdown, spec approval, optional scope).
- **WP3** decision: confirm that “no token” means `auth_type != 'none'` with zero enabled credentials containing a non-empty decryptable secret, and that the `tested=1, test_status='ok'` bypass is removed (public models must be declared `auth_type='none'`).
- **WP4** contract details left to the builder by the spec (lock file format, async read strategy, retry delay, log format) — keep them internal.
- **WP5** decision: acceptable strong-protection backend on Linux (stdlib-only vs. allowing an optional crypto/keyring library).
- `PENDENCIAS.md` summary table inconsistency is a documentation defect only; fix it on the first commit that touches that file.

---

## 10. Execution status (2026-12-28)

| WP | Status | Notes |
|---|---|---|
| WP1 — SMTP delivery | pending (user action) | No Gmail app password in the environment; run `python -m antigravity_plugin smtp` and send a test report. |
| WP2 — Installer on real installation | pending (user action) | Needs confirmation because `INSTALADOR.ps1 -Repair` stops plugin processes; run `powershell -ExecutionPolicy Bypass -File .\install\INSTALADOR.ps1 -Repair -NoDeps`. |
| WP3 — Antigravity tokenless rule | done | `providers.py`, `proxy_manager.py`, `routing.py`, `ui.html`, `site/index.html`, tests (`AntigravityTokenRuleTests` 11 OK). |
| WP4 — Background auto-update in systray | done | `updater.py`, `cli.py`, `server.py`, `tray/update_helpers.ps1`, `tray/restart_for_update.ps1`, `tray/antigravity_tray.ps1`, `tests/test_updater_background.py` (17 OK), `tests/test_tray_update.py` (10, Windows-only). |
| WP5 — Linux portability | done | `security.py`, `startup.py`, `paths.py`, `proxy_manager.start_tray()`, `tests/test_linux_portability.py`, `docs/PORTABILIDADE_LINUX.md`. |

Docs updated: `PENDENCIAS.md` (37 done / 2 pending), `CHANGELOG.md` (`[Não lançado]`), `README.md` (notas de atualização, menu da systray, segurança). `VERSION` unchanged (1.2.1) — bump only on explicit release request. Changes left uncommitted in the working tree; `op.bat` and `nao_enviar_para_github/` untouched.
