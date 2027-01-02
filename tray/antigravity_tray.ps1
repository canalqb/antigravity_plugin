#Requires -Version 5.1
<#
  Antigravity plugin canalqb - icone na area de notificacao (systray) do Windows.
  - Clique esquerdo: abre a interface "Provedores e Modelos".
  - Clique direito: menu de contexto (porta de acesso, servico, notificacoes, etc.).
  - Instancia unica por mutex; recria o icone se o Explorer reiniciar.
  - Iniciado com -Startup pelo VBS/registro do Windows (aguarda alguns segundos).
#>
param([switch]$Startup)

$ErrorActionPreference = 'SilentlyContinue'
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
[System.Windows.Forms.Application]::EnableVisualStyles()

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$AppRoot = Split-Path -Parent $ScriptDir
$VersionFile = Join-Path $AppRoot 'VERSION'
$Version = '0.0.0'
if (Test-Path $VersionFile) { $Version = (Get-Content $VersionFile -Raw).Trim() }
$ProductName = 'Antigravity plugin canalqb'
$MutexName = 'antigravity-plugin-canalqb'
$DataDir = if ($env:ANTIGRAVITY_PLUGIN_DATA_DIR) { $env:ANTIGRAVITY_PLUGIN_DATA_DIR } else { Join-Path $env:LOCALAPPDATA 'antigravity-plugin-canalqb' }
$LogsDir = Join-Path $DataDir 'logs'
if (-not (Test-Path $LogsDir)) { New-Item -ItemType Directory -Path $LogsDir -Force | Out-Null }
$LogFile = Join-Path $LogsDir 'tray.log'

# Auxiliares da atualizacao em segundo plano (tray/update_helpers.ps1)
$UpdateHelpersPath = Join-Path $ScriptDir 'update_helpers.ps1'
if (Test-Path -LiteralPath $UpdateHelpersPath) { . $UpdateHelpersPath }

Add-Type @"
using System;
using System.Runtime.InteropServices;
public class CanalQbTrayNative {
    [DllImport("user32.dll", CharSet = CharSet.Auto)] public static extern IntPtr FindWindow(string lpClassName, string lpWindowName);
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
    [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr hWnd);
    [DllImport("shell32.dll", CharSet = CharSet.Unicode)] public static extern int SetCurrentProcessExplicitAppUserModelID(string appId);
}
"@ -ErrorAction SilentlyContinue

function Focus-ExistingSiteTab {
    param([string[]]$TitlePatterns = @('Antigravity CanalQb', 'Antigravity plugin canalqb', 'antigravity.canalqb.com.br'))
    try {
        Add-Type -AssemblyName UIAutomationClient -ErrorAction SilentlyContinue
        Add-Type -AssemblyName UIAutomationTypes -ErrorAction SilentlyContinue
        $browserNames = @('chrome', 'msedge', 'brave', 'opera', 'firefox', 'vivaldi', 'arc')
        $procs = @(Get-Process -ErrorAction SilentlyContinue | Where-Object {
            $_.MainWindowHandle -ne [IntPtr]::Zero -and ($browserNames -contains $_.ProcessName.ToLowerInvariant())
        })
        foreach ($proc in $procs) {
            $hwnd = $proc.MainWindowHandle
            $title = [string]$proc.MainWindowTitle
            foreach ($pat in $TitlePatterns) {
                if ($title -and $title.IndexOf($pat, [System.StringComparison]::OrdinalIgnoreCase) -ge 0) {
                    if ([CanalQbTrayNative]::IsIconic($hwnd)) { [void][CanalQbTrayNative]::ShowWindow($hwnd, 9) }
                    [void][CanalQbTrayNative]::SetForegroundWindow($hwnd)
                    return $true
                }
            }
            try {
                $win = [System.Windows.Automation.AutomationElement]::FromHandle($hwnd)
                if (-not $win) { continue }
                $tabCond = New-Object System.Windows.Automation.PropertyCondition(
                    [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
                    [System.Windows.Automation.ControlType]::TabItem
                )
                $tabs = $win.FindAll([System.Windows.Automation.TreeScope]::Descendants, $tabCond)
                if (-not $tabs) { continue }
                foreach ($tab in $tabs) {
                    $name = [string]$tab.Current.Name
                    if (-not $name) { continue }
                    foreach ($pat in $TitlePatterns) {
                        if ($name.IndexOf($pat, [System.StringComparison]::OrdinalIgnoreCase) -ge 0) {
                            try {
                                $sel = $tab.GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern)
                                if ($sel) { $sel.Select() }
                            } catch {
                                try {
                                    $inv = $tab.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern)
                                    if ($inv) { $inv.Invoke() }
                                } catch { }
                            }
                            if ([CanalQbTrayNative]::IsIconic($hwnd)) { [void][CanalQbTrayNative]::ShowWindow($hwnd, 9) }
                            [void][CanalQbTrayNative]::SetForegroundWindow($hwnd)
                            return $true
                        }
                    }
                }
            } catch { }
        }
    } catch { }
    return $false
}

function Write-TrayLog([string]$Msg) {
    try {
        $line = (Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + " | $ProductName v$Version | $Msg"
        Add-Content -LiteralPath $LogFile -Value $line -Encoding UTF8
    } catch { }
}

function Resolve-Python {
    $cmd = Get-Command python -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($cmd -and $cmd.Source) { return $cmd.Source }
    $cands = @(
        (Join-Path $env:LOCALAPPDATA 'Python\bin\python.exe'),
        (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe'),
        (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python311\python.exe'),
        'C:\Program Files\Python312\python.exe',
        'C:\Program Files\Python311\python.exe'
    )
    foreach ($c in $cands) { if (Test-Path -LiteralPath $c) { return $c } }
    return $null
}

$script:PythonExe = Resolve-Python
if (-not $script:PythonExe) {
    [System.Windows.Forms.MessageBox]::Show("Python nao encontrado. Reinstale o $ProductName.", $ProductName) | Out-Null
    exit 1
}

function Invoke-Cli {
    param([string[]]$CliArgs, [int]$TimeoutMs = 180000)
    try {
        $psi = New-Object System.Diagnostics.ProcessStartInfo
        $psi.FileName = $script:PythonExe
        $all = @('-m', 'antigravity_plugin') + $CliArgs
        $parts = @()
        foreach ($a in $all) {
            if ($a -match '\s') { $parts += ('"' + ($a -replace '"', '\"') + '"') } else { $parts += $a }
        }
        $psi.Arguments = ($parts -join ' ')
        $psi.WorkingDirectory = $AppRoot
        $psi.UseShellExecute = $false
        $psi.CreateNoWindow = $true
        $psi.RedirectStandardOutput = $true
        $psi.RedirectStandardError = $true
        $psi.EnvironmentVariables['PYTHONPATH'] = (Join-Path $AppRoot 'src')
        $proc = New-Object System.Diagnostics.Process
        $proc.StartInfo = $psi
        [void]$proc.Start()
        $out = $proc.StandardOutput.ReadToEnd()
        $err = $proc.StandardError.ReadToEnd()
        [void]$proc.WaitForExit($TimeoutMs)
        return @{ Code = $proc.ExitCode; Out = $out; Err = $err }
    } catch {
        return @{ Code = 1; Out = ''; Err = $_.Exception.Message }
    }
}

function Invoke-CliJson {
    param([string[]]$CliArgs, [int]$TimeoutMs = 180000)
    $r = Invoke-Cli -CliArgs $CliArgs -TimeoutMs $TimeoutMs
    if ($r.Out) {
        try { return ($r.Out | ConvertFrom-Json) } catch { }
    }
    return $null
}

# ---------------------------------------------------------------------------
# Instancia unica
# ---------------------------------------------------------------------------
$script:CreatedNew = $false
$script:Mutex = New-Object System.Threading.Mutex($true, $MutexName, [ref]$script:CreatedNew)
if (-not $script:CreatedNew) {
    # ja existe: foca a aba ja aberta do site oficial ou abre https://antigravity.canalqb.com.br/
    if (-not (Focus-ExistingSiteTab)) {
        try { Start-Process 'https://antigravity.canalqb.com.br/' } catch { }
    }
    exit 0
}

if ($Startup) { Start-Sleep -Seconds 5 }

# ---------------------------------------------------------------------------
# Estado e interface
# ---------------------------------------------------------------------------
$script:Status = Invoke-CliJson -CliArgs @('status', '--json')
$script:NotifyIcon = $null
$script:Menu = $null
$script:ItemHeader = $null
$script:ItemState = $null
$script:ItemStartup = $null
$script:ItemRestartUpdate = $null
$script:UpdateStatePath = Join-Path $DataDir 'update_state.json'
$script:UpdatePending = $false
$script:UpdateCommit = ''
$script:UpdateProcess = $null
$script:UpdateProcessManual = $false
$script:UpdateNextCheck = (Get-Date)
$script:PendingStartupPrompt = $false
$script:UpdatePromptOpen = $false
$script:LastTrayHandle = [IntPtr]::Zero
$script:LastOpenUiAt = [datetime]::MinValue
$script:IconPath = Join-Path $AppRoot 'assets\tray.ico'
$script:NotificationAppId = 'CanalQb.AntigravityPlugin'

function Get-UiUrl {
    $st = $script:Status
    $base = 'https://antigravity.canalqb.com.br/'
    if ($st -and $st.site_url -and ([string]$st.site_url).Trim().Length -gt 0) {
        $cand = ([string]$st.site_url).Trim()
        if ($cand -match '^https?://' -and $cand -notmatch '^https?://(127\.0\.0\.1|localhost)(:[/]|[:/]|$)') {
            if ($cand.Contains('#')) { $cand = $cand.Substring(0, $cand.IndexOf('#')) }
            $base = $cand.TrimEnd('/') + '/'
        }
    }
    return $base
}

function Register-NotificationIdentity {
    param(
        [string]$AppId = 'CanalQb.AntigravityPlugin',
        [string]$IconUri = ''
    )
    try {
        $key = 'HKCU:\Software\Classes\AppUserModelId\' + $AppId
        if (-not (Test-Path -LiteralPath $key)) {
            New-Item -Path $key -Force -ErrorAction Stop | Out-Null
        }
        New-ItemProperty -Path $key -Name 'DisplayName' -Value 'Antigravity CanalQb' -PropertyType String -Force -ErrorAction Stop | Out-Null
        if ($IconUri) {
            New-ItemProperty -Path $key -Name 'IconUri' -Value $IconUri -PropertyType String -Force -ErrorAction Stop | Out-Null
        }
        return $true
    } catch {
        return $false
    }
}

function New-ToastXml {
    param(
        [string]$Title = '',
        [string]$Message = '',
        [string]$LaunchUrl = ''
    )
    $t = [System.Security.SecurityElement]::Escape([string]$Title)
    $m = [System.Security.SecurityElement]::Escape([string]$Message)
    $toastOpen = '<toast'
    if ($LaunchUrl) {
        $toastOpen += ' activationType="protocol" launch="' + [System.Security.SecurityElement]::Escape([string]$LaunchUrl) + '"'
    }
    $toastOpen += '>'
    return $toastOpen + '<visual><binding template="ToastGeneric"><text>' + $t + '</text><text>' + $m + '</text></binding></visual></toast>'
}

function Open-Ui {
    param([string]$Page = '')
    $now = Get-Date
    if (-not $Page -and ($now - $script:LastOpenUiAt).TotalMilliseconds -lt 600) { return }
    $script:LastOpenUiAt = $now
    [void](Invoke-Cli -CliArgs @('ensure-server'))
    $fresh = Invoke-CliJson -CliArgs @('status', '--json')
    if ($fresh) { $script:Status = $fresh }
    if (-not $Page -and (Focus-ExistingSiteTab)) { return }
    $url = Get-UiUrl
    if ($Page) {
        $sep = if ($url.Contains('?')) { '&' } else { '?' }
        $url = $url + $sep + 'tab=' + [uri]::EscapeDataString($Page)
    }
    try { Start-Process $url } catch { }
}

function Promote-TrayIcon {
    # Windows 11 esconde icones novos na seta "^". Marca a entrada como promovida (IsPromoted=1).
    try {
        $root = 'HKCU:\Control Panel\NotifyIconSettings'
        if (-not (Test-Path $root)) { return }
        Get-ChildItem $root -ErrorAction SilentlyContinue | ForEach-Object {
            $p = Get-ItemProperty $_.PSPath -ErrorAction SilentlyContinue
            if ($p -and $p.InitialTooltip -and ([string]$p.InitialTooltip).StartsWith($ProductName)) {
                $cur = $null
                try { $cur = $p.IsPromoted } catch { }
                if ($cur -ne 1) {
                    try { New-ItemProperty -Path $_.PSPath -Name 'IsPromoted' -Value 1 -PropertyType DWord -Force | Out-Null } catch { }
                }
            }
        }
    } catch { }
}

function Update-TrayState {
    $st = Invoke-CliJson -CliArgs @('status', '--json')
    if (-not $st) { return }
    $script:Status = $st
    Promote-TrayIcon
    $port = $st.port
    $svcStatus = 'parado'
    if ($st.service -and $st.service.status) { $svcStatus = [string]$st.service.status }
    $running = [bool]$st.service_running
    if ($running) { $estado = "Em execucao na porta $port" } else { $estado = "Parado na porta $port" }
    $tip = "$ProductName v$Version - porta $port - $svcStatus"
    if ($tip.Length -gt 63) { $tip = $tip.Substring(0, 60) + '...' }
    if ($script:NotifyIcon) { $script:NotifyIcon.Text = $tip }
    if ($script:ItemHeader) { $script:ItemHeader.Text = "$ProductName v$Version" }
    if ($script:ItemState) { $script:ItemState.Text = "Estado: $estado" }
    if ($script:ItemStartup) {
        if ($st.start_with_windows) { $script:ItemStartup.Checked = $true } else { $script:ItemStartup.Checked = $false }
    }
    try { Update-RestartMenuItem } catch { }
}

function Show-Balloon([string]$Title, [string]$Message, [string]$IconKind = 'Info', [string]$LaunchUrl = '', [switch]$PreferBalloon) {
    $text = [string]$Message
    if ($text.Length -gt 250) { $text = $text.Substring(0, 247) + '...' }
    $shownTitle = [string]$Title
    if (-not $shownTitle) { $shownTitle = 'Antigravity CanalQb' }
    $appId = 'CanalQb.AntigravityPlugin'
    if ($script:NotificationAppId) { $appId = $script:NotificationAppId }
    $shown = $false
    if (-not $PreferBalloon) { try {
        [void][Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
        [void][Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime]
        $xml = New-ToastXml -Title $shownTitle -Message $text -LaunchUrl $LaunchUrl
        $xmlDoc = New-Object Windows.Data.Xml.Dom.XmlDocument
        $xmlDoc.LoadXml($xml)
        $toast = [Windows.UI.Notifications.ToastNotification]::new($xmlDoc)
        [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($appId).Show($toast)
        $shown = $true
    } catch {
        Write-TrayLog ("Toast WinRT indisponivel; usando balloon: " + $_.Exception.Message)
    } }
    if ($shown) { return }
    if (-not $script:NotifyIcon) { return }
    $ico = [System.Windows.Forms.ToolTipIcon]::Info
    if ($IconKind -eq 'Warning') { $ico = [System.Windows.Forms.ToolTipIcon]::Warning }
    elseif ($IconKind -eq 'Error') { $ico = [System.Windows.Forms.ToolTipIcon]::Error }
    $script:NotifyIcon.ShowBalloonTip(6000, $shownTitle, $text, $ico)
}

function Check-Notifications {
    $st = $script:Status
    if (-not $st) { return }
    if (-not $st.counts -or [int]$st.counts.notifications_unread -le 0) { return }
    $items = Invoke-CliJson -CliArgs @('notifications', '--unread', '--json')
    if (-not $items) { return }
    $launch = Get-UiUrl
    if ($launch.Contains('?')) { $launch = $launch + '&tab=notifications' } else { $launch = $launch + '?tab=notifications' }
    foreach ($n in @($items)) {
        if ($n.shown -eq 0 -or $n.shown -eq $false) {
            $kind = 'Info'
            if ($n.severity -eq 'warning') { $kind = 'Warning' }
            elseif ($n.severity -eq 'error') { $kind = 'Error' }
            Show-Balloon -Title ([string]$n.title) -Message ([string]$n.message_safe) -IconKind $kind -LaunchUrl $launch
            [void](Invoke-Cli -CliArgs @('notifications', '--mark-shown', [string]$n.id))
            break
        }
    }
}

function Show-PortDialog {
    $st = $script:Status
    $current = 50999
    if ($st -and $st.port) { $current = [int]$st.port }
    $form = New-Object System.Windows.Forms.Form
    $form.Text = "$ProductName - Porta de acesso"
    $form.Size = New-Object System.Drawing.Size(430, 220)
    $form.StartPosition = 'CenterScreen'
    $form.FormBorderStyle = 'FixedDialog'
    $form.MaximizeBox = $false
    $form.MinimizeBox = $false
    $form.TopMost = $true
    $form.KeyPreview = $true
    $form.Add_KeyDown({
        param($s, $e)
        if ($e.KeyCode -eq [System.Windows.Forms.Keys]::Escape) { $form.Close() }
    })
    $lbl = New-Object System.Windows.Forms.Label
    $lbl.Text = "Porta de acesso do proxy/Antigravity (padrao 50999).`nAceita valores inteiros de 1024 a 65535.`nA porta e testada antes de salvar; em falha o plugin reverte."
    $lbl.Location = New-Object System.Drawing.Point(14, 12)
    $lbl.Size = New-Object System.Drawing.Size(390, 56)
    $form.Controls.Add($lbl)
    $txt = New-Object System.Windows.Forms.TextBox
    $txt.Location = New-Object System.Drawing.Point(14, 78)
    $txt.Size = New-Object System.Drawing.Size(140, 24)
    $txt.Text = [string]$current
    $form.Controls.Add($txt)
    $ok = New-Object System.Windows.Forms.Button
    $ok.Text = 'Salvar e aplicar'
    $ok.Location = New-Object System.Drawing.Point(170, 76)
    $ok.Size = New-Object System.Drawing.Size(120, 28)
    $form.Controls.Add($ok)
    $cancel = New-Object System.Windows.Forms.Button
    $cancel.Text = 'Cancelar'
    $cancel.Location = New-Object System.Drawing.Point(298, 76)
    $cancel.Size = New-Object System.Drawing.Size(90, 28)
    $form.Controls.Add($cancel)
    $statusLbl = New-Object System.Windows.Forms.Label
    $statusLbl.Location = New-Object System.Drawing.Point(14, 116)
    $statusLbl.Size = New-Object System.Drawing.Size(390, 48)
    $statusLbl.ForeColor = [System.Drawing.Color]::DimGray
    $statusLbl.Text = "Porta atual: $current"
    $form.Controls.Add($statusLbl)
    $form.AcceptButton = $ok
    $form.CancelButton = $cancel
    $cancel.Add_Click({ $form.Close() })
    $ok.Add_Click({
        $val = $txt.Text.Trim()
        if ($val -notmatch '^\d+$') { $statusLbl.ForeColor = [System.Drawing.Color]::Firebrick; $statusLbl.Text = 'Informe apenas numeros inteiros.'; return }
        $num = [int]$val
        if ($num -lt 1024 -or $num -gt 65535) { $statusLbl.ForeColor = [System.Drawing.Color]::Firebrick; $statusLbl.Text = 'Porta fora do intervalo 1024-65535.'; return }
        $statusLbl.ForeColor = [System.Drawing.Color]::DimGray
        $statusLbl.Text = 'Aplicando nova porta...'
        $form.Refresh()
        $res = Invoke-CliJson -CliArgs @('set-port', [string]$num, '--json')
        if ($res -and $res.ok) {
            Update-TrayState
            Show-Balloon -Title $ProductName -Message ("Porta de acesso alterada para {0}." -f $num)
            $form.Close()
        } else {
            $msg = 'Falha ao alterar a porta.'
            if ($res -and $res.message) { $msg = [string]$res.message }
            $statusLbl.ForeColor = [System.Drawing.Color]::Firebrick
            $statusLbl.Text = $msg
        }
    })
    [void]$form.ShowDialog()
    $form.Dispose()
}

function Sync-Catalogs {
    $res = Invoke-CliJson -CliArgs @('sync', '--json') -TimeoutMs 300000
    if ($res -and $res.summary) { Show-Balloon -Title "$ProductName - catalogos" -Message ([string]$res.summary) }
    else { Show-Balloon -Title "$ProductName - catalogos" -Message 'Sincronizacao executada.' }
    Update-TrayState
}

function Restart-WebServer {
    try {
        Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { $_.Name -match 'pythonw?\.exe' -and $_.CommandLine -match 'antigravity_plugin\s+serve' } | ForEach-Object {
            try { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue } catch { }
        }
    } catch { }
    Start-Sleep -Milliseconds 600
    [void](Invoke-Cli -CliArgs @('ensure-server'))
}

function Update-RestartMenuItem {
    $state = Read-UpdateState -Path $script:UpdateStatePath
    $pending = Test-UpdatePending -State $state
    $script:UpdatePending = $pending
    $commit = ''
    if ($state) {
        try { if ($state.commit) { $commit = [string]$state.commit } } catch { }
    }
    $script:UpdateCommit = $commit
    if ($script:ItemRestartUpdate) {
        $script:ItemRestartUpdate.Visible = [bool]$pending
        $short = Get-ShortCommit -Commit $commit
        if ($pending -and $short) { $script:ItemRestartUpdate.Text = "Reiniciar para atualizar ($short)" }
        else { $script:ItemRestartUpdate.Text = 'Reiniciar para atualizar' }
    }
}

function Invoke-RestartForUpdate {
    $helper = Join-Path $ScriptDir 'restart_for_update.ps1'
    if (-not (Test-Path -LiteralPath $helper)) {
        Write-TrayLog 'Auxiliar restart_for_update.ps1 nao encontrado.'
        Show-Balloon -Title "$ProductName - atualizacao" -Message 'Nao foi possivel reiniciar para atualizar.' -IconKind Warning
        return
    }
    if (-not $script:PythonExe -or -not (Test-Path -LiteralPath $script:PythonExe)) {
        Write-TrayLog 'Python nao encontrado para reiniciar.'
        Show-Balloon -Title "$ProductName - atualizacao" -Message 'Python nao encontrado para reiniciar.' -IconKind Warning
        return
    }
    try {
        $argLine = Get-UpdateRestartArguments -WaitPid $PID -HelperPath $helper
        Start-Process -FilePath 'powershell.exe' -ArgumentList $argLine -WindowStyle Hidden | Out-Null
    } catch {
        Write-TrayLog ("Falha ao iniciar auxiliar de reinicio: " + $_.Exception.Message)
        Show-Balloon -Title "$ProductName - atualizacao" -Message 'Nao foi possivel reiniciar para atualizar.' -IconKind Warning
        return
    }
    Write-TrayLog ("Reinicio para atualizar solicitado (PID " + $PID + ").")
    try { if ($script:NotifyIcon) { $script:NotifyIcon.Visible = $false; $script:NotifyIcon.Dispose() } } catch { }
    [Environment]::Exit(0)
}

function Show-UpdatePrompt {
    param([string]$Commit)
    if ($script:UpdatePromptOpen) { return }
    $script:UpdatePromptOpen = $true
    try {
        $short = Get-ShortCommit -Commit $Commit
        $label = $short
        if (-not $label) { $label = 'mais recente' }
        $msg = "Uma nova atualizacao foi baixada (commit $label).`n`nDeseja atualizar e reiniciar o aplicativo agora?`n`nClique em Sim para atualizar e reiniciar.`nClique em Nao para lembrar novamente em 2 horas."
        $res = [System.Windows.Forms.MessageBox]::Show(
            $msg,
            "$ProductName - atualizacao",
            [System.Windows.Forms.MessageBoxButtons]::YesNo,
            [System.Windows.Forms.MessageBoxIcon]::Question,
            [System.Windows.Forms.MessageBoxDefaultButton]::Button1
        )
        if ($res -eq [System.Windows.Forms.DialogResult]::Yes) {
            Write-TrayLog ("Usuario confirmou atualizar e reiniciar (commit " + $Commit + ").")
            Invoke-RestartForUpdate
        } else {
            $snoozeHours = 2
            try { $snoozeHours = [double](Get-UpdateSnoozeHours) } catch { }
            Set-UpdateSnooze -Path $script:UpdateStatePath -Hours $snoozeHours | Out-Null
            Write-TrayLog ("Usuario adiou atualizacao por " + $snoozeHours + " horas (commit " + $Commit + ").")
        }
    } catch {
        Write-TrayLog ("Erro no prompt de atualizacao: " + $_.Exception.Message)
    } finally {
        $script:UpdatePromptOpen = $false
    }
}

function Start-BackgroundUpdate {
    param([switch]$Manual)
    if ($script:UpdateProcess) {
        if ($Manual) { Show-Balloon -Title "$ProductName - atualizacao" -Message 'Atualizacao ja em andamento.' }
        return
    }
    $progressFile = Get-UpdateProgressPath -DataDir $DataDir
    Remove-Item -LiteralPath $progressFile -Force -ErrorAction SilentlyContinue
    $proc = Start-UpdateProcess -PythonExe $script:PythonExe -AppRoot $AppRoot -ProgressFile $progressFile
    if (-not $proc) {
        Write-TrayLog 'Nao foi possivel iniciar o processo de atualizacao.'
        if ($Manual) { Show-Balloon -Title "$ProductName - atualizacao" -Message 'Nao foi possivel iniciar a atualizacao.' -IconKind Warning }
        return
    }
    $script:UpdateProcess = $proc
    $script:UpdateProcessManual = [bool]$Manual
    Write-TrayLog ("Verificacao de atualizacao iniciada em segundo plano (manual=" + [bool]$Manual + ").")
    if ($Manual) { Show-Balloon -Title "$ProductName - atualizacao" -Message 'Verificando e aplicando atualizacoes em segundo plano...' }
}

function Complete-BackgroundUpdate {
    $proc = $script:UpdateProcess
    if (-not $proc) { return }
    $manual = $script:UpdateProcessManual
    $r = Read-UpdateProcessResult -Process $proc
    try { $proc.Dispose() } catch { }
    $script:UpdateProcess = $null
    $script:UpdateProcessManual = $false
    $res = $r.Result
    if ($res -and $res.busy) {
        Write-TrayLog 'Atualizador ocupado; nova tentativa no proximo ciclo.'
        if ($manual) { Show-Balloon -Title "$ProductName - atualizacao" -Message 'Atualizacao ja em andamento.' }
    } elseif ($res -and $res.ok -and $res.updated) {
        $commit = [string]$res.commit
        Write-TrayLog ("Atualizacao aplicada em segundo plano: " + $commit)
        Update-RestartMenuItem
        try {
            Write-TrayLog 'Reiniciando servidor local para carregar a atualizacao...'
            Restart-WebServer
        } catch {
            Write-TrayLog ("Falha ao reiniciar servidor local: " + $_.Exception.Message)
        }
        $state = Read-UpdateState -Path $script:UpdateStatePath
        if (-not $state) { $state = [pscustomobject]@{ pending_restart = $true; commit = $commit; notified_commit = '' } }
        if (Test-UpdateNotificationDue -State $state -Commit $commit) {
            Show-UpdatePrompt -Commit $commit
        } elseif ($manual) {
            Show-Balloon -Title "$ProductName - atualizacao" -Message 'Atualizacao pronta. Use o menu do icone para reiniciar.'
        }
    } elseif ($res -and $res.ok -and -not $res.updated) {
        Write-TrayLog 'Sistema ja esta na versao mais recente.'
        if ($manual) { Show-Balloon -Title "$ProductName" -Message ([string]$res.message) }
        Update-RestartMenuItem
    } elseif ($res -and $res.error) {
        Write-TrayLog ("Falha na atualizacao: " + [string]$res.error)
        if ($manual) { Show-Balloon -Title "$ProductName - atualizacao" -Message ("Falha: " + [string]$res.error) -IconKind Error }
    } else {
        Write-TrayLog ("Resposta inesperada do atualizador. code=" + [string]$r.Code + " err=" + [string]$r.Err)
        if ($manual) { Show-Balloon -Title "$ProductName - atualizacao" -Message 'Nao foi possivel concluir a atualizacao.' -IconKind Warning }
    }
    $script:UpdateNextCheck = (Get-Date).AddMinutes((Get-UpdateIntervalMinutes))
}

function Set-Service([string]$Action) {
    $res = Invoke-CliJson -CliArgs @('service', $Action, '--json')
    Update-TrayState
    $msg = "$Action concluido."
    if ($res -and $res.ok -eq $false) { $msg = "Falha em $Action." }
    Show-Balloon -Title $ProductName -Message $msg
}

function Toggle-Startup {
    $st = $script:Status
    $enabled = $false
    if ($st -and $st.start_with_windows) { $enabled = $true }
    $target = -not $enabled
    $arg = 'off'
    if ($target) { $arg = 'on' }
    $res = Invoke-CliJson -CliArgs @('startup', $arg, '--json')
    Update-TrayState
    if ($script:ItemStartup) { $script:ItemStartup.Checked = $target }
}

function Prepare-FullUninstallScript {
    param(
        [Parameter(Mandatory = $true)][string]$AppDir,
        [Parameter(Mandatory = $true)][string]$DataDirectory,
        [int]$WaitPid = 0,
        [string]$TempRoot = $env:TEMP
    )
    $srcInstaller = Join-Path $AppDir 'install\INSTALADOR.ps1'
    $srcHelpers = Join-Path $AppDir 'install\install_helpers.ps1'
    if (-not (Test-Path -LiteralPath $srcInstaller)) {
        throw "Instalador nao encontrado em $srcInstaller"
    }
    if (-not (Test-Path -LiteralPath $srcHelpers)) {
        throw "Auxiliar do instalador nao encontrado em $srcHelpers"
    }
    $stage = Join-Path $TempRoot ('antigravity-uninstall-' + [Guid]::NewGuid().ToString('N').Substring(0, 8))
    New-Item -ItemType Directory -Path $stage -Force | Out-Null
    $dstInstaller = Join-Path $stage 'INSTALADOR.ps1'
    $dstHelpers = Join-Path $stage 'install_helpers.ps1'
    Copy-Item -LiteralPath $srcInstaller -Destination $dstInstaller -Force
    Copy-Item -LiteralPath $srcHelpers -Destination $dstHelpers -Force
    $wrapper = Join-Path $stage 'run_uninstall.ps1'
    $qInst = $dstInstaller.Replace("'", "''")
    $qApp = $AppDir.Replace("'", "''")
    $qData = $DataDirectory.Replace("'", "''")
    $qStage = $stage.Replace('"', '""')
    $lines = @(
        '$ErrorActionPreference = ''Continue'''
        ("if ($WaitPid -gt 0) {")
        ('    $deadline = (Get-Date).AddSeconds(10)')
        ("    while ((Get-Date) -lt `$deadline -and (Get-Process -Id $WaitPid -ErrorAction SilentlyContinue)) { Start-Sleep -Milliseconds 200 }")
        ('}')
        ('Start-Sleep -Milliseconds 350')
        ("& '$qInst' -Uninstall -RemoveData -InstallDir '$qApp' -DataDir '$qData'")
        ('$code = $LASTEXITCODE')
        ('Write-Host ''''')
        ('if ($code -eq 0) { Write-Host ''Desinstalacao completa concluida. Esta janela fechara em instantes...'' -ForegroundColor Green }')
        ('else { Write-Host (''Desinstalacao finalizada com avisos (codigo '' + $code + '').'') -ForegroundColor Yellow }')
        ('Start-Sleep -Seconds 3')
        ("Start-Process -FilePath 'cmd.exe' -ArgumentList '/c timeout /t 2 /nobreak >nul & rmdir /s /q ""$qStage""' -WindowStyle Hidden")
    )
    [System.IO.File]::WriteAllText($wrapper, ($lines -join "`r`n"), (New-Object System.Text.UTF8Encoding($true)))
    return @{ StageDir = $stage; WrapperPath = $wrapper; InstallerPath = $dstInstaller }
}

function Invoke-FullUninstall {
    $msg = "Deseja desinstalar completamente o $ProductName?`n`n" +
           "Esta acao ira:`n" +
           "- Encerrar o servico/proxy local e a systray;`n" +
           "- Restaurar a configuracao do Antigravity IDE;`n" +
           "- Remover atalhos, Iniciar com o Windows e Aplicativos instalados;`n" +
           "- Apagar todos os arquivos do aplicativo e dados/tokens locais em:`n  $DataDir`n`n" +
           "Esta operacao nao pode ser desfeita. Deseja continuar?"
    $ans = [System.Windows.Forms.MessageBox]::Show(
        $msg,
        "$ProductName - Desinstalacao completa",
        [System.Windows.Forms.MessageBoxButtons]::YesNo,
        [System.Windows.Forms.MessageBoxIcon]::Warning,
        [System.Windows.Forms.MessageBoxDefaultButton]::Button2
    )
    if ($ans -ne [System.Windows.Forms.DialogResult]::Yes) { return }
    try {
        $plan = Prepare-FullUninstallScript -AppDir $AppRoot -DataDirectory $DataDir -WaitPid $PID
        Start-Process -FilePath 'powershell.exe' -WorkingDirectory $env:TEMP -ArgumentList ('-NoProfile -ExecutionPolicy Bypass -File "' + $plan.WrapperPath + '"') | Out-Null
        Write-TrayLog ("Desinstalacao completa iniciada (PID $PID).")
        try { if ($script:NotifyIcon) { $script:NotifyIcon.Visible = $false; $script:NotifyIcon.Dispose() } } catch { }
        try { if ($script:Mutex) { $script:Mutex.ReleaseMutex() } } catch { }
        [Environment]::Exit(0)
    } catch {
        Write-TrayLog ("Falha ao iniciar desinstalacao completa: " + $_.Exception.Message)
        [System.Windows.Forms.MessageBox]::Show(
            ("Nao foi possivel iniciar a desinstalacao completa:`n" + $_.Exception.Message),
            "$ProductName - Desinstalacao",
            [System.Windows.Forms.MessageBoxButtons]::OK,
            [System.Windows.Forms.MessageBoxIcon]::Error
        ) | Out-Null
    }
}

# ---------------------------------------------------------------------------
# Icone e menu de contexto
# ---------------------------------------------------------------------------
try {
    try {
        [void][CanalQbTrayNative]::SetCurrentProcessExplicitAppUserModelID($script:NotificationAppId)
        $iconUri = ''
        if (Test-Path -LiteralPath $script:IconPath) {
            try { $iconUri = ([System.Uri]$script:IconPath).AbsoluteUri } catch { }
        }
        [void](Register-NotificationIdentity -AppId $script:NotificationAppId -IconUri $iconUri)
    } catch {
        Write-TrayLog ("Falha ao registrar identidade de notificacao: " + $_.Exception.Message)
    }
    if (Test-Path -LiteralPath $script:IconPath) {
        $icon = New-Object System.Drawing.Icon($script:IconPath)
    } else {
        $icon = [System.Drawing.SystemIcons]::Application
    }
    $script:NotifyIcon = New-Object System.Windows.Forms.NotifyIcon
    $script:NotifyIcon.Icon = $icon
    $script:NotifyIcon.Text = "$ProductName v$Version"
    $script:Menu = New-Object System.Windows.Forms.ContextMenuStrip

    $item = New-Object System.Windows.Forms.ToolStripMenuItem
    $item.Text = "$ProductName v$Version"
    $item.Enabled = $false
    $script:Menu.Items.Add($item) | Out-Null
    $script:ItemHeader = $item

    $item = New-Object System.Windows.Forms.ToolStripMenuItem
    $item.Text = 'Estado: verificando...'
    $item.Enabled = $false
    $script:Menu.Items.Add($item) | Out-Null
    $script:ItemState = $item

    [void]$script:Menu.Items.Add((New-Object System.Windows.Forms.ToolStripSeparator))

    $item = New-Object System.Windows.Forms.ToolStripMenuItem
    $item.Text = 'Abrir Provedores e Modelos'
    $item.Font = New-Object System.Drawing.Font($item.Font, [System.Drawing.FontStyle]::Bold)
    $item.Add_Click({ Open-Ui })
    [void]$script:Menu.Items.Add($item)

    $item = New-Object System.Windows.Forms.ToolStripMenuItem
    $item.Text = 'Configuracoes...'
    $item.Add_Click({ Show-PortDialog })
    [void]$script:Menu.Items.Add($item)

    $item = New-Object System.Windows.Forms.ToolStripMenuItem
    $item.Text = 'Alterar porta de acesso...'
    $item.Add_Click({ Show-PortDialog })
    [void]$script:Menu.Items.Add($item)

    $item = New-Object System.Windows.Forms.ToolStripMenuItem
    $item.Text = 'Atualizar catalogos agora'
    $item.Add_Click({ Sync-Catalogs })
    [void]$script:Menu.Items.Add($item)

    $item = New-Object System.Windows.Forms.ToolStripMenuItem
    $item.Text = 'Atualizar sistema agora'
    $item.Add_Click({ Start-BackgroundUpdate -Manual })
    [void]$script:Menu.Items.Add($item)

    $item = New-Object System.Windows.Forms.ToolStripMenuItem
    $item.Text = 'Reiniciar para atualizar'
    $item.Visible = $false
    $item.Add_Click({ Invoke-RestartForUpdate })
    [void]$script:Menu.Items.Add($item)
    $script:ItemRestartUpdate = $item

    $item = New-Object System.Windows.Forms.ToolStripMenuItem
    $item.Text = 'Central de notificacoes'
    $item.Add_Click({ Open-Ui -Page 'notifications' })
    [void]$script:Menu.Items.Add($item)

    $serviceMenu = New-Object System.Windows.Forms.ToolStripMenuItem
    $serviceMenu.Text = 'Servico'
    foreach ($actionDef in @(@('Iniciar', 'start'), @('Parar', 'stop'), @('Reiniciar', 'restart'))) {
        $sub = New-Object System.Windows.Forms.ToolStripMenuItem
        $sub.Text = $actionDef[0]
        $act = $actionDef[1]
        $sub.Add_Click({ Set-Service $act }.GetNewClosure())
        [void]$serviceMenu.DropDownItems.Add($sub)
    }
    [void]$script:Menu.Items.Add($serviceMenu)

    $item = New-Object System.Windows.Forms.ToolStripMenuItem
    $item.Text = 'Iniciar com o Windows'
    $item.CheckOnClick = $false
    $item.Add_Click({ Toggle-Startup })
    [void]$script:Menu.Items.Add($item)
    $script:ItemStartup = $item

    $item = New-Object System.Windows.Forms.ToolStripMenuItem
    $item.Text = 'Abrir pasta de logs'
    $item.Add_Click({ Start-Process explorer.exe -ArgumentList $LogsDir })
    [void]$script:Menu.Items.Add($item)

    $item = New-Object System.Windows.Forms.ToolStripMenuItem
    $item.Text = 'Sobre / Versao'
    $item.Add_Click({
        $st = $script:Status
        $port = 50999; $ui = 50998
        if ($st) { $port = $st.port; $ui = $st.web_port }
        $txt = "$ProductName`nv$Version`n`nPorta de acesso: $port`nInterface: https://antigravity.canalqb.com.br/`n`nPublicador: CanalQb`nhttps://canalqb.com.br"
        [System.Windows.Forms.MessageBox]::Show($txt, "$ProductName - Sobre") | Out-Null
    })
    [void]$script:Menu.Items.Add($item)

    [void]$script:Menu.Items.Add((New-Object System.Windows.Forms.ToolStripSeparator))

    $item = New-Object System.Windows.Forms.ToolStripMenuItem
    $item.Text = 'Desinstalar completamente...'
    $item.ForeColor = [System.Drawing.Color]::Firebrick
    $item.Add_Click({ Invoke-FullUninstall })
    [void]$script:Menu.Items.Add($item)

    $item = New-Object System.Windows.Forms.ToolStripMenuItem
    $item.Text = 'Sair'
    $item.Add_Click({
        try {
            if ($script:NotifyIcon) { $script:NotifyIcon.Visible = $false; $script:NotifyIcon.Dispose() }
            [System.Windows.Forms.Application]::Exit()
        } catch { }
        [Environment]::Exit(0)
    })
    [void]$script:Menu.Items.Add($item)

    $script:Menu.Add_Opening({ try { Update-RestartMenuItem } catch { } })
    $script:NotifyIcon.ContextMenuStrip = $script:Menu
    $script:NotifyIcon.Add_MouseClick({
        param($sender, $e)
        if ($e.Button -eq [System.Windows.Forms.MouseButtons]::Left) { Open-Ui }
    })
    $script:NotifyIcon.Add_MouseDoubleClick({
        param($sender, $e)
        if ($e.Button -eq [System.Windows.Forms.MouseButtons]::Left) { Open-Ui }
    })
    $script:NotifyIcon.Add_BalloonTipClicked({
        try {
            $st = Read-UpdateState -Path $script:UpdateStatePath
            if (Test-UpdatePending -State $st) {
                $c = [string]$script:UpdateCommit
                try { if ($st.commit) { $c = [string]$st.commit } } catch { }
                Show-UpdatePrompt -Commit $c
                return
            }
        } catch { }
        Open-Ui -Page 'notifications'
    })

    # garante proxy/servico e servidor da UI ao iniciar
    [void](Invoke-Cli -CliArgs @('ensure-server'))
    $st = Invoke-CliJson -CliArgs @('service', 'start', '--json')
    Update-TrayState
    Update-RestartMenuItem
    # Reinicio da aplicacao ou do computador limpa o adiamento (snooze) da atualizacao.
    Clear-UpdateSnooze -Path $script:UpdateStatePath | Out-Null
    $startupState = Read-UpdateState -Path $script:UpdateStatePath
    if (Test-UpdatePending -State $startupState) {
        $startupCommit = ''
        try { if ($startupState.commit) { $startupCommit = [string]$startupState.commit } } catch { }
        if (Test-UpdateNotificationDue -State $startupState -Commit $startupCommit) { $script:PendingStartupPrompt = $true }
    }
    $script:LastTrayHandle = [CanalQbTrayNative]::FindWindow('Shell_TrayWnd', $null)
    $script:NotifyIcon.Visible = $true
    Write-TrayLog "Systray iniciado (Startup=$Startup)"

    function Ensure-WebServerAlive {
        try {
            $webPort = 50998
            if ($script:Status -and $script:Status.web_port) { $webPort = [int]$script:Status.web_port }
            $alive = $false
            try {
                $r = Invoke-WebRequest -Uri ("http://127.0.0.1:$webPort/api/status") -TimeoutSec 2 -UseBasicParsing -ErrorAction Stop
                if ($r.StatusCode -eq 200 -and ([string]$r.Content) -match '(?i)antigravity') { $alive = $true }
            } catch { $alive = $false }
            if ($alive) { return }
            Write-TrayLog "Servidor local (porta $webPort) inativo ou ocupado por outro app; recuperando automaticamente..."
            [void](Invoke-Cli -CliArgs @('ensure-server'))
        } catch { }
    }

    $timer = New-Object System.Windows.Forms.Timer
    $timer.Interval = 10000
    $timer.Add_Tick({
        try {
            Ensure-WebServerAlive
            Update-TrayState
            $h = [CanalQbTrayNative]::FindWindow('Shell_TrayWnd', $null)
            if ($h -ne $script:LastTrayHandle) {
                $script:LastTrayHandle = $h
                if ($script:NotifyIcon) { $script:NotifyIcon.Visible = $false; $script:NotifyIcon.Visible = $true }
            }
            Check-Notifications
        } catch { }
    })
    $timer.Start()

    # Atualizacao automatica em segundo plano: primeira checagem imediata na inicializacao,
    # depois a cada UpdateIntervalMinutes (padrao 720 = 12 horas). O timer de 1s verifica se o
    # processo Python oculto terminou e exibe o prompt para atualizar e reiniciar.
    $script:UpdateNextCheck = (Get-Date)
    $updTimer = New-Object System.Windows.Forms.Timer
    $updTimer.Interval = 1000
    $updTimer.Add_Tick({
        try {
            if ($script:UpdateProcess) {
                if ($script:UpdateProcess.HasExited) { Complete-BackgroundUpdate }
                return
            }
            if ($script:PendingStartupPrompt) {
                $script:PendingStartupPrompt = $false
                $stPrompt = Read-UpdateState -Path $script:UpdateStatePath
                if (Test-UpdatePending -State $stPrompt) {
                    $cPrompt = ''
                    try { if ($stPrompt.commit) { $cPrompt = [string]$stPrompt.commit } } catch { }
                    if (Test-UpdateNotificationDue -State $stPrompt -Commit $cPrompt) { Show-UpdatePrompt -Commit $cPrompt }
                }
                return
            }
            if ((Get-Date) -lt $script:UpdateNextCheck) { return }
            $script:UpdateNextCheck = (Get-Date).AddMinutes((Get-UpdateIntervalMinutes))
            Start-BackgroundUpdate
        } catch {
            Write-TrayLog ("Erro no ciclo de atualizacao: " + $_.Exception.Message)
        }
    })
    $updTimer.Start()

    [System.Windows.Forms.Application]::Run()
} catch {
    Write-TrayLog ("Erro no systray: " + $_.Exception.Message)
    exit 1
} finally {
    try { if ($script:NotifyIcon) { $script:NotifyIcon.Visible = $false; $script:NotifyIcon.Dispose() } } catch { }
    try { if ($script:Mutex) { $script:Mutex.ReleaseMutex() } } catch { }
}
