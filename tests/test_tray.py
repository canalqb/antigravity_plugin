"""Testes de regressao do systray (URL do site e identidade das notificacoes)."""
from __future__ import annotations

import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TRAY = ROOT / "tray" / "antigravity_tray.ps1"
UI = ROOT / "src" / "antigravity_plugin" / "ui.html"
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


def _extract_function(name: str) -> str:
    script = (
        "$errors = $null; "
        "$tokens = $null; "
        "$ast = [System.Management.Automation.Language.Parser]::ParseFile(%s, [ref]$tokens, [ref]$errors); "
        "$fn = $ast.FindAll({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq %s }, $true) | Select-Object -First 1; "
        "if (-not $fn) { exit 3 }; "
        "Write-Output $fn.Extent.Text"
    ) % (_ps_quote(str(TRAY)), _ps_quote(name))
    cp = _run_ps(script)
    if cp.returncode != 0:
        raise AssertionError("funcao %s ausente em tray: %s%s" % (name, cp.stdout, cp.stderr))
    return cp.stdout


class TrayScriptTests(unittest.TestCase):
    def test_tray_script_parses(self):
        script = (
            "$errors = $null; "
            "[void][System.Management.Automation.Language.Parser]::ParseFile(%s, [ref]$null, [ref]$errors); "
            "if ($errors -and $errors.Count -gt 0) { $errors | ForEach-Object { Write-Output $_.Message }; exit 1 }"
        ) % _ps_quote(str(TRAY))
        cp = _run_ps(script)
        self.assertEqual(cp.returncode, 0, "erro de sintaxe no tray: %s%s" % (cp.stdout, cp.stderr))

    def test_get_ui_url_opens_official_site_from_systray(self):
        """A systray abre https://antigravity.canalqb.com.br/ (e foca aba existente se ja aberta)."""
        fn = _extract_function("Get-UiUrl")
        ps = "\n".join([
            fn,
            "$script:Status = [pscustomobject]@{ site_url = 'https://antigravity.canalqb.com.br/'; web_port = 50998 }",
            "$with_site = Get-UiUrl",
            "$script:Status = $null",
            "$fallback = Get-UiUrl",
            "$script:Status = [pscustomobject]@{ site_url = 'http://127.0.0.1:50998/'; web_port = 51000 }",
            "$local_ignored = Get-UiUrl",
            "Write-Output ('SITE=' + $with_site)",
            "Write-Output ('FALLBACK=' + $fallback)",
            "Write-Output ('LOCAL=' + $local_ignored)",
        ])
        cp = _run_ps(ps)
        self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)
        lines = dict(line.split("=", 1) for line in cp.stdout.splitlines() if "=" in line)
        self.assertEqual(lines.get("SITE"), "https://antigravity.canalqb.com.br/")
        self.assertEqual(lines.get("FALLBACK"), "https://antigravity.canalqb.com.br/")
        self.assertEqual(lines.get("LOCAL"), "https://antigravity.canalqb.com.br/")

    def test_second_instance_and_double_click_open_official_site_and_esc_closes_form(self):
        text = TRAY.read_text(encoding="utf-8-sig", errors="replace")
        self.assertNotIn("ensure-server', '--open'", text)
        self.assertNotIn("Interface local: http://127.0.0.1", text)
        self.assertIn("https://antigravity.canalqb.com.br/", text)
        self.assertIn("Focus-ExistingSiteTab", text)
        self.assertIn("Add_MouseDoubleClick", text)
        self.assertIn("$form.KeyPreview = $true", text)
        self.assertIn("Keys]::Escape", text)
        self.assertIn("$form.CancelButton = $cancel", text)

    def test_notification_toast_uses_own_aumid_and_registers_display_name(self):
        text = TRAY.read_text(encoding="utf-8-sig", errors="replace")
        self.assertIn("SetCurrentProcessExplicitAppUserModelID", text)
        self.assertIn("ToastNotificationManager", text)
        self.assertIn("AppUserModelId", text)
        self.assertIn("Antigravity CanalQb", text)
        self.assertIn("Register-NotificationIdentity", text)
        self.assertIn("ShowBalloonTip", text, "fallback balloon deve ser preservado")

    def test_notification_identity_registration_and_toast_xml(self):
        fn_register = _extract_function("Register-NotificationIdentity")
        fn_xml = _extract_function("New-ToastXml")
        app_id = "CanalQb.AntigravityPlugin.Test"
        ps = "\n".join([
            fn_register,
            fn_xml,
            "$registered = Register-NotificationIdentity -AppId %s -IconUri 'file:///C:/tmp/tray.ico'" % _ps_quote(app_id),
            "$props = Get-ItemProperty -Path ('HKCU:\\Software\\Classes\\AppUserModelId\\' + %s) -ErrorAction SilentlyContinue" % _ps_quote(app_id),
            "$display = if ($props) { [string]$props.DisplayName } else { '' }",
            "$xml = New-ToastXml -Title 'Token <valido> & ok' -Message 'Mensagem \"teste\"'",
            "Write-Output ('REGISTERED=' + $registered)",
            "Write-Output ('DISPLAY=' + $display)",
            "Write-Output ('XML=' + $xml)",
            "try { Remove-Item -Path ('HKCU:\\Software\\Classes\\AppUserModelId\\' + %s) -Recurse -Force -ErrorAction SilentlyContinue } catch { }" % _ps_quote(app_id),
        ])
        cp = _run_ps(ps)
        self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)
        lines = dict(line.split("=", 1) for line in cp.stdout.splitlines() if "=" in line)
        self.assertEqual(lines.get("REGISTERED"), "True")
        self.assertEqual(lines.get("DISPLAY"), "Antigravity CanalQb")
        xml = lines.get("XML", "")
        self.assertIn("Token &lt;valido&gt; &amp; ok", xml)
        self.assertIn("Mensagem", xml)
        self.assertIn("ToastGeneric", xml)

    def test_ui_has_revalidate_all_button_and_endpoint_call(self):
        text = UI.read_text(encoding="utf-8", errors="replace")
        self.assertIn("/api/notifications/revalidate-all", text)
        self.assertIn("revalidateAllNotifs", text)
        self.assertIn("Revalidar todas", text)

    def test_explain_notification_renders_revalidate_button_icon(self):
        import shutil
        node = shutil.which("node")
        if not node:
            self.skipTest("node ausente para validar o script da interface")
        text = UI.read_text(encoding="utf-8", errors="replace")

        def extract(name: str) -> str:
            start = text.find("function %s(" % name)
            self.assertGreaterEqual(start, 0, "funcao JS %s ausente em ui.html" % name)
            end = text.find("\n}\n", start)
            self.assertGreaterEqual(end, 0, "fim da funcao JS %s ausente em ui.html" % name)
            return text[start:end + 3]

        script = "\n".join([
            "const ICONS={refresh:'fa-rotate'};",
            "function ico(name){ return '<i class=\"'+name+'\"></i>'; }",
            "function esc(s){ return String(s==null?'':s); }",
            "function fmtDate(s){ return String(s||''); }",
            "function closeDialog(){}",
            "function toast(){}",
            "function showTab(){}",
            "function revalidateNotif(){}",
            "const state={notifications:[{id:1,severity:'warning',title:'Token invalido',message_safe:'401 unauthorized',auto_revalidate:1,resolved_at:null,created_at:'',events:[],action_required:1}]};",
            "const els={'dialog-box':{innerHTML:''},'dialog-bg':{classList:{add(){}}},'dlg-close':{},'dlg-reval':{},'dlg-go':{}};",
            "const document={getElementById:(id)=>els[id]};",
            extract("buildNotifExplanation"),
            extract("explainNotif"),
            "explainNotif(1);",
            "const html=els['dialog-box'].innerHTML;",
            "if(!html.includes('dlg-reval')) throw new Error('botao Revalidar token ausente');",
            "if(!html.includes('<i class=\"refresh\"></i>')) throw new Error('icone do botao Revalidar token ausente');",
            "process.stdout.write('OK');",
        ])
        cp = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=30, encoding="utf-8", errors="replace")
        self.assertEqual(cp.returncode, 0, "explainNotif falhou: %s%s" % (cp.stdout, cp.stderr))
        self.assertEqual(cp.stdout, "OK")

    def test_tray_menu_hides_github_and_stages_full_uninstall(self):
        import tempfile
        text = TRAY.read_text(encoding="utf-8-sig", errors="replace")
        self.assertNotIn("(GitHub)", text)
        self.assertIn("Atualizar sistema agora", text)
        self.assertIn("Desinstalar completamente...", text)
        self.assertIn("Invoke-FullUninstall", text)
        fn = _extract_function("Prepare-FullUninstallScript")
        with tempfile.TemporaryDirectory(prefix="apc-tray-uninst-") as td:
            app_dir = Path(td) / "app"
            (app_dir / "install").mkdir(parents=True)
            (app_dir / "install" / "INSTALADOR.ps1").write_text("# inst\n", encoding="utf-8")
            (app_dir / "install" / "install_helpers.ps1").write_text("# helpers\n", encoding="utf-8")
            data_dir = Path(td) / "data"
            temp_root = Path(td) / "tmp"
            temp_root.mkdir()
            ps = "\n".join([
                fn,
                "$plan = Prepare-FullUninstallScript -AppDir %s -DataDirectory %s -WaitPid 12345 -TempRoot %s"
                % (_ps_quote(str(app_dir)), _ps_quote(str(data_dir)), _ps_quote(str(temp_root))),
                "$errors = $null",
                "[void][System.Management.Automation.Language.Parser]::ParseFile($plan.WrapperPath, [ref]$null, [ref]$errors)",
                "if ($errors -and $errors.Count -gt 0) { $errors | ForEach-Object { Write-Output $_.Message }; exit 4 }",
                "Write-Output ('STAGE=' + $plan.StageDir)",
                "Write-Output ('WRAPPER=' + (Test-Path -LiteralPath $plan.WrapperPath))",
                "Write-Output ('INST=' + (Test-Path -LiteralPath $plan.InstallerPath))",
                "Write-Output ('HELPERS=' + (Test-Path -LiteralPath (Join-Path $plan.StageDir 'install_helpers.ps1')))",
                "$body = Get-Content -LiteralPath $plan.WrapperPath -Raw",
                "Write-Output ('HAS_REMOVE_DATA=' + $body.Contains('-Uninstall -RemoveData'))",
            ])
            cp = _run_ps(ps)
            self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)
            lines = dict(line.split("=", 1) for line in cp.stdout.splitlines() if "=" in line)
            self.assertEqual(lines.get("WRAPPER"), "True")
            self.assertEqual(lines.get("INST"), "True")
            self.assertEqual(lines.get("HELPERS"), "True")
            self.assertEqual(lines.get("HAS_REMOVE_DATA"), "True")
            self.assertFalse(lines.get("STAGE", "").startswith(str(app_dir)))


if __name__ == "__main__":
    unittest.main(verbosity=2)
