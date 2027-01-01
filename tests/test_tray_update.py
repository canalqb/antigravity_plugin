"""Testes da atualizacao automatica em segundo plano na bandeja (systray).

Padrao de tests/test_tray.py (analise sintatica e comportamento via powershell.exe).
Quando o PowerShell nao esta disponivel (ex.: ambiente Linux de testes), a classe
e ignorada em vez de falhar.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TRAY = ROOT / "tray" / "antigravity_tray.ps1"
HELPERS = ROOT / "tray" / "update_helpers.ps1"
RESTART = ROOT / "tray" / "restart_for_update.ps1"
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


def _parse_file(path: Path) -> str:
    return (
        "$errors = $null; "
        "[void][System.Management.Automation.Language.Parser]::ParseFile(%s, [ref]$null, [ref]$errors); "
        "if ($errors -and $errors.Count -gt 0) { $errors | ForEach-Object { Write-Output $_.Message }; exit 1 }"
    ) % _ps_quote(str(path))


def _has_ps() -> bool:
    return shutil.which(POWERSHELL) is not None


@unittest.skipUnless(_has_ps(), "powershell.exe ausente (testes da bandeja exigem Windows)")
class TrayUpdateTests(unittest.TestCase):
    def test_scripts_parse(self):
        for path in (TRAY, HELPERS, RESTART):
            cp = _run_ps(_parse_file(path))
            self.assertEqual(cp.returncode, 0, "erro de sintaxe em %s: %s%s" % (path.name, cp.stdout, cp.stderr))

    def test_scripts_have_utf8_bom(self):
        for path in (TRAY, HELPERS, RESTART):
            self.assertTrue(path.read_bytes().startswith(b"\xef\xbb\xbf"), "BOM UTF-8 ausente em %s" % path.name)

    def test_tray_update_prompt_and_snooze_contract(self):
        text = TRAY.read_text(encoding="utf-8-sig", errors="replace")
        self.assertIn("Show-UpdatePrompt", text)
        self.assertIn("Set-UpdateSnooze", text)
        self.assertIn("Get-UpdateSnoozeHours", text)
        self.assertIn("Test-UpdateNotificationDue", text)
        self.assertIn("Clear-UpdateSnooze", text)
        self.assertIn("update_helpers.ps1", text)
        self.assertIn(". $UpdateHelpersPath", text)
        self.assertNotIn("AddSeconds(20)", text)
        self.assertNotIn("AddHours(6)", text)
        self.assertNotIn("Show-UpdateModal", text)
        self.assertNotIn("Invoke-UpdateFlow", text)

    def test_tray_menu_and_background_flow_contract(self):
        text = TRAY.read_text(encoding="utf-8-sig", errors="replace")
        self.assertIn("Reiniciar para atualizar", text)
        self.assertIn("Invoke-RestartForUpdate", text)
        self.assertIn("Start-BackgroundUpdate", text)
        self.assertIn("Complete-BackgroundUpdate", text)
        self.assertIn("update", text)
        self.assertIn("restart_for_update.ps1", text)
        self.assertIn("Restart-WebServer", text)
        self.assertIn("Test-UpdatePending", text)
        self.assertNotIn("Invoke-WebRequest", text)

    def test_restart_helper_contract(self):
        text = RESTART.read_text(encoding="utf-8-sig", errors="replace")
        self.assertIn("service", text)
        self.assertIn("'restart'", text)
        self.assertIn("ensure-server", text)
        self.assertIn("'update', '--clear-pending'", text)
        self.assertIn("launch_tray.vbs", text)
        self.assertIn("Wait-OldTrayExit", text)

    def test_read_update_state_tolerates_missing_and_invalid_files(self):
        with tempfile.TemporaryDirectory() as td:
            good = Path(td) / "good.json"
            good.write_text('{"commit":"abcdef1234567890","pending_restart":true,"notified_commit":""}', encoding="utf-8")
            bad = Path(td) / "bad.json"
            bad.write_text("{nao e json", encoding="utf-8")
            ps = "\n".join([
                ". %s" % _ps_quote(str(HELPERS)),
                "$missing = Read-UpdateState -Path %s" % _ps_quote(str(Path(td) / "ausente.json")),
                "$bad = Read-UpdateState -Path %s" % _ps_quote(str(bad)),
                "$empty = Read-UpdateState -Path ''",
                "$good = Read-UpdateState -Path %s" % _ps_quote(str(good)),
                "Write-Output ('MISSING=' + ($null -eq $missing))",
                "Write-Output ('BAD=' + ($null -eq $bad))",
                "Write-Output ('EMPTY=' + ($null -eq $empty))",
                "Write-Output ('COMMIT=' + [string]$good.commit)",
                "Write-Output ('PENDING=' + (Test-UpdatePending -State $good))",
            ])
            cp = _run_ps(ps)
            self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)
            lines = dict(line.split("=", 1) for line in cp.stdout.splitlines() if "=" in line)
            self.assertEqual(lines.get("MISSING"), "True")
            self.assertEqual(lines.get("BAD"), "True")
            self.assertEqual(lines.get("EMPTY"), "True")
            self.assertEqual(lines.get("COMMIT"), "abcdef1234567890")
            self.assertEqual(lines.get("PENDING"), "True")

    def test_pending_and_notification_dedup(self):
        ps = "\n".join([
            ". %s" % _ps_quote(str(HELPERS)),
            "$p1 = [pscustomobject]@{ commit = 'aaaa1111bbbb2222'; pending_restart = $true; notified_commit = '' }",
            "$p2 = [pscustomobject]@{ commit = 'aaaa1111bbbb2222'; pending_restart = $true; notified_commit = 'aaaa1111bbbb2222' }",
            "$p3 = [pscustomobject]@{ commit = 'aaaa1111bbbb2222'; pending_restart = $false; notified_commit = '' }",
            "$p4 = [pscustomobject]@{ commit = 'aaaa1111bbbb2222'; pending_restart = 'true'; notified_commit = $null }",
            "Write-Output ('P1=' + (Test-UpdatePending -State $p1))",
            "Write-Output ('P3=' + (Test-UpdatePending -State $p3))",
            "Write-Output ('P4=' + (Test-UpdatePending -State $p4))",
            "Write-Output ('DUE1=' + (Test-UpdateNotificationDue -State $p1 -Commit 'aaaa1111bbbb2222'))",
            "Write-Output ('DUE2=' + (Test-UpdateNotificationDue -State $p2 -Commit 'aaaa1111bbbb2222'))",
            "Write-Output ('DUE3=' + (Test-UpdateNotificationDue -State $p3 -Commit 'aaaa1111bbbb2222'))",
            "Write-Output ('DUE4=' + (Test-UpdateNotificationDue -State $p4 -Commit 'cccc3333dddd4444'))",
            "Write-Output ('SHORT=' + (Get-ShortCommit -Commit 'aaaa1111bbbb2222'))",
        ])
        cp = _run_ps(ps)
        self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)
        lines = dict(line.split("=", 1) for line in cp.stdout.splitlines() if "=" in line)
        self.assertEqual(lines.get("P1"), "True")
        self.assertEqual(lines.get("P3"), "False")
        self.assertEqual(lines.get("P4"), "True")
        self.assertEqual(lines.get("DUE1"), "True")
        self.assertEqual(lines.get("DUE2"), "False")
        self.assertEqual(lines.get("DUE3"), "False")
        self.assertEqual(lines.get("DUE4"), "True")
        self.assertEqual(lines.get("SHORT"), "aaaa111")

    def test_update_interval_minutes(self):
        ps = "\n".join([
            ". %s" % _ps_quote(str(HELPERS)),
            "$env:ANTIGRAVITY_UPDATE_INTERVAL_MINUTES = ''",
            "$d = Get-UpdateIntervalMinutes",
            "$env:ANTIGRAVITY_UPDATE_INTERVAL_MINUTES = '2'",
            "$min = Get-UpdateIntervalMinutes",
            "$env:ANTIGRAVITY_UPDATE_INTERVAL_MINUTES = '45'",
            "$custom = Get-UpdateIntervalMinutes",
            "$env:ANTIGRAVITY_UPDATE_INTERVAL_MINUTES = 'invalido'",
            "$invalid = Get-UpdateIntervalMinutes",
            "Write-Output ('DEFAULT=' + $d)",
            "Write-Output ('MIN=' + $min)",
            "Write-Output ('CUSTOM=' + $custom)",
            "Write-Output ('INVALID=' + $invalid)",
        ])
        cp = _run_ps(ps)
        self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)
        lines = dict(line.split("=", 1) for line in cp.stdout.splitlines() if "=" in line)
        self.assertEqual(lines.get("DEFAULT"), "720")
        self.assertEqual(lines.get("MIN"), "5")
        self.assertEqual(lines.get("CUSTOM"), "45")
        self.assertEqual(lines.get("INVALID"), "720")

    def test_process_and_restart_argument_builders(self):
        ps = "\n".join([
            ". %s" % _ps_quote(str(HELPERS)),
            "$a = Get-UpdateProcessArguments -ProgressFile 'C:\\dados\\update-progress.json'",
            "$b = Get-UpdateProcessArguments",
            "$c = Get-UpdateRestartArguments -WaitPid 4321 -HelperPath 'C:\\app\\tray\\restart_for_update.ps1'",
            "$p = Get-UpdateProgressPath -DataDir 'C:\\dados'",
            "Write-Output ('A=' + $a)",
            "Write-Output ('B=' + $b)",
            "Write-Output ('C=' + $c)",
            "Write-Output ('P=' + $p)",
        ])
        cp = _run_ps(ps)
        self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)
        lines = dict(line.split("=", 1) for line in cp.stdout.splitlines() if "=" in line)
        self.assertIn("-m antigravity_plugin update --json", lines.get("A", ""))
        self.assertIn("--progress-file", lines.get("A", ""))
        self.assertIn("update-progress.json", lines.get("A", ""))
        self.assertEqual(lines.get("B"), "-m antigravity_plugin update --json")
        self.assertIn("-WaitPid 4321", lines.get("C", ""))
        self.assertIn("restart_for_update.ps1", lines.get("C", ""))
        self.assertIn("-WindowStyle Hidden", lines.get("C", ""))
        self.assertTrue(lines.get("P", "").endswith("update-progress.json"))

    def test_start_update_process_returns_null_for_missing_python(self):
        ps = "\n".join([
            ". %s" % _ps_quote(str(HELPERS)),
            "$p = Start-UpdateProcess -PythonExe 'C:\\nao\\existe\\python.exe' -AppRoot 'C:\\tmp' -ProgressFile ''",
            "Write-Output ('NULL=' + ($null -eq $p))",
        ])
        cp = _run_ps(ps)
        self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)
        self.assertIn("NULL=True", cp.stdout)

    def test_snooze_helpers_and_notification_due(self):
        with tempfile.TemporaryDirectory() as td:
            state_path = Path(td) / "update_state.json"
            initial = {
                "commit": "aaaa1111bbbb2222",
                "pending_restart": True,
                "notified_commit": "aaaa1111bbbb2222",
            }
            state_path.write_text(json.dumps(initial), encoding="utf-8")
            ps = "\n".join([
                ". %s" % _ps_quote(str(HELPERS)),
                "$p = %s" % _ps_quote(str(state_path)),
                "$iso = Set-UpdateSnooze -Path $p -Hours 2",
                "$s1 = Read-UpdateState -Path $p",
                "Write-Output ('SNOOZE_SET=' + [bool]$iso)",
                "Write-Output ('SNOOZE_ACTIVE=' + (Test-UpdateSnoozeActive -State $s1))",
                "Write-Output ('DUE_DURING_SNOOZE=' + (Test-UpdateNotificationDue -State $s1 -Commit 'aaaa1111bbbb2222'))",
                "Write-Output ('COMMIT_PRESERVED=' + [string]$s1.commit)",
                "Write-Output ('PENDING_PRESERVED=' + (Test-UpdatePending -State $s1))",
                "[void](Set-UpdateSnooze -Path $p -Until ([DateTimeOffset]::Now.AddMinutes(-1)))",
                "$s2 = Read-UpdateState -Path $p",
                "Write-Output ('SNOOZE_EXPIRED_ACTIVE=' + (Test-UpdateSnoozeActive -State $s2))",
                "Write-Output ('DUE_AFTER_EXPIRE=' + (Test-UpdateNotificationDue -State $s2 -Commit 'aaaa1111bbbb2222'))",
                "$cleared = Clear-UpdateSnooze -Path $p",
                "$s3 = Read-UpdateState -Path $p",
                "Write-Output ('CLEARED=' + [bool]$cleared)",
                "Write-Output ('HAS_SNOOZE_AFTER_CLEAR=' + [bool]($s3.PSObject.Properties['snooze_until']))",
                "Write-Output ('DUE_AFTER_CLEAR=' + (Test-UpdateNotificationDue -State $s3 -Commit 'aaaa1111bbbb2222'))",
                "Write-Output ('DUE_NEW_COMMIT=' + (Test-UpdateNotificationDue -State $s3 -Commit 'cccc3333dddd4444'))",
                "Write-Output ('CLEAR_MISSING=' + (Clear-UpdateSnooze -Path (Join-Path %s 'nao_existe.json')))" % _ps_quote(td),
            ])
            cp = _run_ps(ps)
            self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)
            lines = dict(line.split("=", 1) for line in cp.stdout.splitlines() if "=" in line)
            self.assertEqual(lines.get("SNOOZE_SET"), "True")
            self.assertEqual(lines.get("SNOOZE_ACTIVE"), "True")
            self.assertEqual(lines.get("DUE_DURING_SNOOZE"), "False")
            self.assertEqual(lines.get("COMMIT_PRESERVED"), "aaaa1111bbbb2222")
            self.assertEqual(lines.get("PENDING_PRESERVED"), "True")
            self.assertEqual(lines.get("SNOOZE_EXPIRED_ACTIVE"), "False")
            self.assertEqual(lines.get("DUE_AFTER_EXPIRE"), "True")
            self.assertEqual(lines.get("CLEARED"), "True")
            self.assertEqual(lines.get("HAS_SNOOZE_AFTER_CLEAR"), "False")
            self.assertEqual(lines.get("DUE_AFTER_CLEAR"), "False")
            self.assertEqual(lines.get("DUE_NEW_COMMIT"), "True")
            self.assertEqual(lines.get("CLEAR_MISSING"), "False")


if __name__ == "__main__":
    unittest.main(verbosity=2)
