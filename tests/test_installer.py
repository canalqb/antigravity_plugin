"""Testes de regressao do instalador.

Cobrem a falha real da etapa 5/6: um processo do plugin com cwd em
<InstallDir>\\src impede a remocao da pasta no Windows; o instalador antigo
silenciava o erro do Remove-Item e o Copy-Item seguinte aninhava o codigo em
<InstallDir>\\src\\src, quebrando o passo 6 (No module named antigravity_plugin).
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HELPERS = ROOT / "install" / "install_helpers.ps1"
INSTALLER = ROOT / "install" / "INSTALADOR.ps1"
POWERSHELL = "powershell.exe"


def _ps_quote(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def _run_ps(script: str, timeout: int = 90) -> subprocess.CompletedProcess:
    return subprocess.run(
        [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
        capture_output=True,
        text=True,
        timeout=timeout,
        encoding="utf-8",
        errors="replace",
    )


class InstallerRegressionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="apc-installer-"))
        self.proc = None
        self.repo = self.tmp / "repo"
        self.install = self.tmp / "installed"
        self.fake = self.tmp / "fake"
        self._make_fake_package()

    def tearDown(self):
        if self.proc is not None and self.proc.poll() is None:
            try:
                self.proc.kill()
                self.proc.wait(timeout=5)
            except Exception:
                pass
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make_fake_package(self):
        pkg = self.fake / "antigravity_plugin"
        pkg.mkdir(parents=True)
        (pkg / "__init__.py").write_text("", encoding="utf-8")
        (pkg / "__main__.py").write_text(
            "import time\ntime.sleep(120)\n", encoding="utf-8"
        )

    def _make_repo(self):
        (self.repo / "src" / "antigravity_plugin").mkdir(parents=True)
        (self.repo / "src" / "antigravity_plugin" / "__main__.py").write_text("NEW\n", encoding="utf-8")
        (self.repo / "tray").mkdir(parents=True)
        (self.repo / "tray" / "antigravity_tray.ps1").write_text("# tray\n", encoding="utf-8")
        (self.repo / "assets").mkdir(parents=True)
        (self.repo / "assets" / "tray.ico").write_bytes(b"ico")
        (self.repo / "install").mkdir(parents=True)
        (self.repo / "install" / "INSTALADOR.ps1").write_text("# inst\n", encoding="utf-8")
        (self.repo / "VERSION").write_text("9.9.9\n", encoding="utf-8")

    def _make_old_install(self):
        old_pkg = self.install / "src" / "antigravity_plugin"
        old_pkg.mkdir(parents=True)
        (old_pkg / "__main__.py").write_text("OLD\n", encoding="utf-8")
        (old_pkg / "stale_module.py").write_text("stale = True\n", encoding="utf-8")

    def _spawn_server_with_locked_cwd(self) -> int:
        env = dict(os.environ)
        env["PYTHONPATH"] = str(self.fake)
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "antigravity_plugin", "serve", "--port", "59999"],
            cwd=str(self.install / "src"),
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        deadline = time.time() + 10
        while time.time() < deadline:
            if self.proc.poll() is not None:
                self.fail("processo auxiliar encerrou antes do teste")
            # confirma pelo WMI que o comando e visivel como servidor do plugin
            check = _run_ps(
                "(Get-CimInstance Win32_Process -Filter 'ProcessId=%d').CommandLine" % self.proc.pid
            )
            if "antigravity_plugin" in (check.stdout or ""):
                return self.proc.pid
            time.sleep(0.2)
        self.fail("nao foi possivel confirmar o processo auxiliar")

    def test_installer_is_non_interactive_and_reopens_closed_apps(self):
        text = INSTALLER.read_text(encoding="utf-8-sig", errors="replace")
        self.assertNotIn("Read-Host", text, "instalador nao deve pedir confirmacao interativa")
        self.assertNotIn("Read-AgentChoice", text, "instalador nao deve usar Read-AgentChoice")
        self.assertNotIn("[S/n]", text, "instalador nao deve exibir prompt [S/n]")
        self.assertIn("Save-ClosedAppRecord", text)
        self.assertIn("Restore-ClosedApps", text)
        self.assertIn("install-reopen.json", text)
        start = text.find("function Close-AntigravityIdeIfRunning")
        self.assertGreater(start, 0)
        end = text.find("\n}\n", start)
        fn = text[start:end + 3]
        self.assertIn("Save-ClosedAppRecord", fn)
        self.assertNotIn("Read-Host", fn)
        self.assertNotIn("Read-AgentChoice", fn)

    def test_closed_app_record_helpers_roundtrip_and_restore(self):
        state = self.tmp / "install-reopen.json"
        fake_exe = self.tmp / "FakeApp.exe"
        fake_exe.write_bytes(b"MZ")
        missing_exe = self.tmp / "MissingApp.exe"
        ps = "\n".join([
            ". " + _ps_quote(str(HELPERS)),
            "$state = " + _ps_quote(str(state)),
            "$exe = " + _ps_quote(str(fake_exe)),
            "[void](Save-ClosedAppRecord -StatePath $state -Name 'FakeApp' -Path $exe)",
            "[void](Save-ClosedAppRecord -StatePath $state -Name 'FakeApp' -Path $exe)",
            "$recs = @(Get-ClosedAppRecords -StatePath $state)",
            "Write-Output ('COUNT=' + $recs.Count + ';NAME=' + $recs[0].name + ';PATH=' + $recs[0].path)",
            "$script:started = @()",
            "function Start-Process { param([string]$FilePath) if (-not (Test-Path -LiteralPath $FilePath)) { throw 'not found' }; $script:started += $FilePath }",
            "$restored = @(Restore-ClosedApps -StatePath $state)",
            "Write-Output ('RESTORED=' + ($restored -join ',') + ';STARTED=' + ($script:started -join ',') + ';EXISTS=' + (Test-Path -LiteralPath $state))",
            "[void](Save-ClosedAppRecord -StatePath $state -Name 'MissingApp' -Path " + _ps_quote(str(missing_exe)) + ")",
            "$r2 = @(Restore-ClosedApps -StatePath $state)",
            "Write-Output ('MISSING_COUNT=' + $r2.Count + ';MISSING_EXISTS=' + (Test-Path -LiteralPath $state))",
        ])
        cp = _run_ps(ps)
        self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)
        self.assertIn("COUNT=1;NAME=FakeApp;PATH=" + str(fake_exe), cp.stdout)
        self.assertIn("RESTORED=FakeApp;STARTED=" + str(fake_exe) + ";EXISTS=False", cp.stdout)
        self.assertIn("MISSING_COUNT=0;MISSING_EXISTS=False", cp.stdout)

    def test_helpers_file_exists_and_installer_uses_it(self):
        self.assertTrue(HELPERS.is_file(), "install/install_helpers.ps1 ausente")
        text = INSTALLER.read_text(encoding="utf-8", errors="replace")
        self.assertIn("install_helpers.ps1", text)
        self.assertIn("Stop-PluginProcesses", text)
        self.assertIn("Sync-PluginDirectories", text)
        self.assertNotIn("Remove-Item -LiteralPath $dest -Recurse -Force -ErrorAction SilentlyContinue", text)
        self.assertGreaterEqual(text.count("src\\antigravity_plugin\\__main__.py"), 2)

    def test_powershell_scripts_parse(self):
        script = (
            "$errors = $null; "
            "[void][System.Management.Automation.Language.Parser]::ParseFile(%s, [ref]$null, [ref]$errors); "
            "if ($errors -and $errors.Count -gt 0) { $errors | ForEach-Object { Write-Output $_.Message }; exit 1 }"
        )
        for path in (INSTALLER, HELPERS):
            cp = _run_ps(script % _ps_quote(str(path)))
            self.assertEqual(cp.returncode, 0, "erro de sintaxe em %s: %s%s" % (path.name, cp.stdout, cp.stderr))

    def test_installer_has_utf8_bom_and_port_validation(self):
        raw = INSTALLER.read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"), "INSTALADOR.ps1 deve ter BOM UTF-8 para PowerShell 5.1")
        text = raw.decode("utf-8-sig")
        self.assertIn("Close-AntigravityIdeIfRunning", text)
        self.assertIn("Wait-LocalApiReady", text)
        self.assertIn("Show-AgentsTable", text)
        self.assertIn("Write-Step -Number 10 -Total", text)
        self.assertNotIn("Write-Step '9/10 Validacao final'", text)
        # Extrai e testa Test-ValidPort no PowerShell real
        ps = "\n".join([
            "$errors = $null; $tokens = $null",
            "$ast = [System.Management.Automation.Language.Parser]::ParseFile(%s, [ref]$tokens, [ref]$errors)" % _ps_quote(str(INSTALLER)),
            "$fn = $ast.FindAll({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Test-ValidPort' }, $true) | Select-Object -First 1",
            "Invoke-Expression $fn.Extent.Text",
            "$ok1 = Test-ValidPort -Candidate 50999",
            "$ok2 = Test-ValidPort -Candidate 51001",
            "$bad1 = Test-ValidPort -Candidate 80",
            "$bad2 = Test-ValidPort -Candidate 11434",
            "$bad3 = Test-ValidPort -Candidate 50998",
            "$bad4 = Test-ValidPort -Candidate 70000",
            "Write-Output ('RES=' + $ok1 + ',' + $ok2 + ',' + $bad1 + ',' + $bad2 + ',' + $bad3 + ',' + $bad4)",
        ])
        cp = _run_ps(ps)
        self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)
        self.assertIn("RES=True,True,False,False,False,False", cp.stdout)

    def test_installer_bootstraps_uv_claude_and_installs_tests_all_modules(self):
        text = INSTALLER.read_text(encoding="utf-8-sig", errors="replace")
        # Etapa 1 garante pre-requisitos de todos os modulos (uv + Claude Code CLI)
        self.assertIn("function Ensure-Uv", text)
        self.assertIn("function Ensure-ClaudeCli", text)
        self.assertIn("Ensure-Uv", text.split("# --- 2/10")[0])
        self.assertIn("Ensure-ClaudeCli", text.split("# --- 2/10")[0])
        self.assertIn("astral-sh.uv", text)
        self.assertIn("@anthropic-ai/claude-code", text)
        # Invoke-PluginCli aceita timeout configuravel (modulos podem baixar/instalar por minutos)
        self.assertIn("[int]$TimeoutMs = 180000", text)
        # Nunca trava: le stdout/stderr em paralelo, fecha stdin, aplica o tempo limite e mata a arvore
        self.assertIn("ReadToEndAsync()", text)
        self.assertIn("StandardInput.Close()", text)
        self.assertIn("$p.WaitForExit(200)", text)
        self.assertIn("taskkill.exe /F /T /PID", text)
        self.assertIn("TimedOut = $timedOut", text)
        # Etapa 8.1 instala os modulos com timeout estendido e testa cada modulo
        self.assertIn("install-modules", text)
        self.assertIn("-TimeoutMs 1800000", text)
        self.assertIn("test-modules", text)
        self.assertIn("installed_count", text)
        self.assertIn("failed_count", text)
        self.assertIn("excedeu o tempo limite", text)
        # Lista por modulo e continuidade mesmo com falhas parciais
        self.assertIn("modules", text.lower())

    def test_invoke_plugin_cli_does_not_deadlock_and_enforces_timeout(self):
        # Pacote falso que escreve muito em stderr (encheria o buffer do pipe e travaria a leitura sequencial)
        big = self.tmp / "big"
        pkg = big / "src" / "antigravity_plugin"
        pkg.mkdir(parents=True)
        (pkg / "__init__.py").write_text("", encoding="utf-8")
        (pkg / "__main__.py").write_text(
            "import sys\nsys.stderr.write('x' * 200000)\nsys.stderr.flush()\nprint('{\"ok\":true}')\n",
            encoding="utf-8",
        )
        ps = "\n".join([
            "$tokens = $null; $errors = $null",
            "$ast = [System.Management.Automation.Language.Parser]::ParseFile(%s, [ref]$tokens, [ref]$errors)" % _ps_quote(str(INSTALLER)),
            "$fn = $ast.FindAll({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Invoke-PluginCli' }, $true) | Select-Object -First 1",
            "Invoke-Expression $fn.Extent.Text",
            "$r1 = Invoke-PluginCli -PythonExe %s -SourceRoot %s -DataDirectory %s -CliArgs @() -TimeoutMs 20000 -Label 'teste grande'" % (
                _ps_quote(sys.executable), _ps_quote(str(big)), _ps_quote(str(self.tmp))),
            "Write-Output ('R1=' + $r1.Code + '|' + $r1.Out.Trim() + '|' + $r1.TimedOut + '|' + $r1.Err.Length)",
            "$sw = [System.Diagnostics.Stopwatch]::StartNew()",
            "$r2 = Invoke-PluginCli -PythonExe %s -SourceRoot %s -DataDirectory %s -CliArgs @() -TimeoutMs 1500 -Label 'teste timeout'" % (
                _ps_quote(sys.executable), _ps_quote(str(self.fake)), _ps_quote(str(self.tmp))),
            "$sw.Stop()",
            "Write-Output ('R2=' + $r2.Code + '|' + $r2.TimedOut + '|' + [int]$sw.Elapsed.TotalSeconds)",
            "Write-Output ('R2ERR=' + ($r2.Err -replace '[\\r\\n]+', ' '))",
        ])
        cp = _run_ps(ps, timeout=60)
        self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)
        self.assertIn("R1=0|{\"ok\":true}|False|200000", cp.stdout)
        self.assertRegex(cp.stdout, r"R2=124\|True\|\d+")
        m = __import__("re").search(r"R2=124\|True\|(\d+)", cp.stdout)
        self.assertLess(int(m.group(1)), 20, "tempo limite nao encerrou o processo travado")
        self.assertIn("Tempo limite", cp.stdout)

    def test_sync_fails_cleanly_when_src_is_locked_by_running_process(self):
        self.assertTrue(HELPERS.is_file(), "install/install_helpers.ps1 ausente")
        self._make_repo()
        self._make_old_install()
        pid = self._spawn_server_with_locked_cwd()
        ps = "\n".join([
            ". " + _ps_quote(str(HELPERS)),
            "$baseline = @(Get-PluginProcessIds)",
            "try {",
            "  Sync-PluginDirectories -RepoRoot %s -InstallDir %s" % (_ps_quote(self.repo), _ps_quote(self.install)),
            "  Write-Output 'SYNC_UNEXPECTED_OK'",
            "  exit 0",
            "} catch {",
            "  Write-Output ('SYNC_ERROR: ' + $_.Exception.Message)",
            "  exit 7",
            "}",
        ])
        cp = _run_ps(ps)
        self.assertEqual(cp.returncode, 7, "copia deveria falhar com src bloqueado: %s%s" % (cp.stdout, cp.stderr))
        self.assertFalse((self.install / "src" / "src").exists(), "nao deve aninhar src\\src")
        self.assertEqual(self.proc.poll(), None, "processo auxiliar deveria continuar vivo")
        self.assertNotIn(str(pid), "")

    def test_stop_and_sync_replaces_src_without_nesting(self):
        self.assertTrue(HELPERS.is_file(), "install/install_helpers.ps1 ausente")
        self._make_repo()
        self._make_old_install()
        pid = self._spawn_server_with_locked_cwd()
        ps = "\n".join([
            ". " + _ps_quote(str(HELPERS)),
            "$baseline = @(Get-PluginProcessIds | Where-Object { [int]$_ -ne %d })" % pid,
            "$remaining = @(Stop-PluginProcesses -ExcludeProcessIds $baseline)",
            "if (Get-Process -Id %d -ErrorAction SilentlyContinue) { Write-Output 'DUMMY_STILL_ALIVE'; exit 3 }" % pid,
            "Sync-PluginDirectories -RepoRoot %s -InstallDir %s" % (_ps_quote(self.repo), _ps_quote(self.install)),
            "Write-Output 'SYNC_OK'",
        ])
        cp = _run_ps(ps)
        self.assertEqual(cp.returncode, 0, "sync falhou: %s%s" % (cp.stdout, cp.stderr))
        self.assertIn("SYNC_OK", cp.stdout)
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.fail("processo com cwd em src nao foi encerrado")
        self.assertFalse((self.install / "src" / "src").exists(), "src\\src nao deve existir")
        main = self.install / "src" / "antigravity_plugin" / "__main__.py"
        self.assertTrue(main.is_file(), "modulo do plugin ausente apos sync")
        self.assertEqual(main.read_text(encoding="utf-8").strip(), "NEW")
        self.assertFalse((self.install / "src" / "antigravity_plugin" / "stale_module.py").exists())
        self.assertTrue((self.install / "tray" / "antigravity_tray.ps1").is_file())
        self.assertTrue((self.install / "assets" / "tray.ico").is_file())

    def test_single_inplace_progress_bar_and_status_line(self):
        text = INSTALLER.read_text(encoding="utf-8-sig", errors="replace")
        self.assertNotIn("Write-Progress", text, "nao deve duplicar barra com Write-Progress")
        self.assertIn("function Init-InstallProgress", text)
        self.assertIn("function Update-InstallProgress", text)
        self.assertIn("function Finish-InstallProgress", text)
        self.assertIn("[Console]::SetCursorPosition(0, $script:ProgressTop)", text)
        self.assertIn("[Console]::SetCursorPosition(0, $script:ProgressTop + 1)", text)
        self.assertIn("Instalando: ", text)
        # Exercita as funcoes em modo redirecionado (sem TTY) para garantir ausencia de erro de handle
        ps = "\n".join([
            "$errors = $null; $tokens = $null",
            "$ast = [System.Management.Automation.Language.Parser]::ParseFile(%s, [ref]$tokens, [ref]$errors)" % _ps_quote(str(INSTALLER)),
            "foreach ($name in @('Get-ElapsedText','Get-ConsoleSafeWidth','Init-InstallProgress','Update-InstallProgress','Finish-InstallProgress')) {",
            "  $fn = $ast.FindAll({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq $name }, $true) | Select-Object -First 1",
            "  Invoke-Expression $fn.Extent.Text",
            "}",
            "$script:Stopwatch = [System.Diagnostics.Stopwatch]::StartNew()",
            "$script:TotalSteps = 10; $script:CurrentStep = 3; $VerboseLog = $false",
            "$script:ProgressActive = $false; $script:ProgressTop = -1; $script:ProgressCanRewrite = $false",
            "$script:ProgressPct = 0; $script:ProgressDetail = ''; $script:ProgressStepTitle = ''",
            "Init-InstallProgress",
            "Update-InstallProgress -Percent 35 -Detail 'Node.js v24'",
            "Finish-InstallProgress -FinalMessage 'Concluido!'",
        ])
        cp = _run_ps(ps)
        self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)
        self.assertIn("35%", cp.stdout)
        self.assertIn("Node.js v24", cp.stdout)
        self.assertIn("100%", cp.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
