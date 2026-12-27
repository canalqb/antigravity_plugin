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
$DataDir = Join-Path $env:LOCALAPPDATA 'antigravity-plugin-canalqb'
$LogsDir = Join-Path $DataDir 'logs'
if (-not (Test-Path $LogsDir)) { New-Item -ItemType Directory -Path $LogsDir -Force | Out-Null }
$LogFile = Join-Path $LogsDir 'tray.log'

Add-Type @"
using System;
using System.Runtime.InteropServices;
public class CanalQbTrayNative {
    [DllImport("user32.dll", CharSet = CharSet.Auto)] public static extern IntPtr FindWindow(string lpClassName, string lpWindowName);
    [DllImport("shell32.dll", CharSet = CharSet.Unicode)] public static extern int SetCurrentProcessExplicitAppUserModelID(string appId);
}
"@ -ErrorAction SilentlyContinue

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
    # ja existe: abre o site oficial na interface padrao
    $webPort = 50998
    $st0 = Invoke-CliJson -CliArgs @('status', '--json')
    if ($st0 -and $st0.web_port) { $webPort = [int]$st0.web_port }
    try { Start-Process ('https://antigravity.canalqb.com.br/?api_port=' + $webPort) } catch { }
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
$script:LastTrayHandle = [IntPtr]::Zero
$script:IconPath = Join-Path $AppRoot 'assets\tray.ico'
$script:NotificationAppId = 'CanalQb.AntigravityPlugin'

function Get-UiUrl {
    $st = $script:Status
    $webPort = 50998
    if ($st -and $st.web_port) { $webPort = [int]$st.web_port }
    $base = 'https://antigravity.canalqb.com.br/'
    if ($st -and $st.site_url -and ([string]$st.site_url).Trim().Length -gt 0) {
        $cand = ([string]$st.site_url).Trim()
        if ($cand -match '^https?://' -and $cand -notmatch '^https?://(127\.0\.0\.1|localhost)(:[/]|[:/]|$)') {
            if ($cand.Contains('#')) { $cand = $cand.Substring(0, $cand.IndexOf('#')) }
            $base = $cand.TrimEnd('/') + '/'
        }
    }
    return ($base + '?api_port=' + $webPort)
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
    [void](Invoke-Cli -CliArgs @('ensure-server'))
    $fresh = Invoke-CliJson -CliArgs @('status', '--json')
    if ($fresh) { $script:Status = $fresh }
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
}

function Show-Balloon([string]$Title, [string]$Message, [string]$IconKind = 'Info', [string]$LaunchUrl = '') {
    $text = [string]$Message
    if ($text.Length -gt 250) { $text = $text.Substring(0, 247) + '...' }
    $shownTitle = [string]$Title
    if (-not $shownTitle) { $shownTitle = 'Antigravity CanalQb' }
    $appId = 'CanalQb.AntigravityPlugin'
    if ($script:NotificationAppId) { $appId = $script:NotificationAppId }
    $shown = $false
    try {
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
    }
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

function Show-UpdateModal {
    $form = New-Object System.Windows.Forms.Form
    $form.Text = "$ProductName - Atualizando"
    $form.ClientSize = New-Object System.Drawing.Size(420, 132)
    $form.StartPosition = 'CenterScreen'
    $form.FormBorderStyle = 'FixedDialog'
    $form.MaximizeBox = $false
    $form.MinimizeBox = $false
    $form.TopMost = $true
    $form.ShowInTaskbar = $false
    $lbl = New-Object System.Windows.Forms.Label
    $lbl.Location = New-Object System.Drawing.Point(16, 14)
    $lbl.Size = New-Object System.Drawing.Size(388, 40)
    $lbl.Text = 'Verificando atualizacoes...'
    $form.Controls.Add($lbl)
    $bar = New-Object System.Windows.Forms.ProgressBar
    $bar.Location = New-Object System.Drawing.Point(16, 60)
    $bar.Size = New-Object System.Drawing.Size(388, 26)
    $bar.Minimum = 0; $bar.Maximum = 100; $bar.Value = 0
    $form.Controls.Add($bar)
    $pct = New-Object System.Windows.Forms.Label
    $pct.Location = New-Object System.Drawing.Point(16, 92)
    $pct.Size = New-Object System.Drawing.Size(388, 22)
    $pct.TextAlign = 'MiddleCenter'
    $pct.Text = '0%'
    $form.Controls.Add($pct)
    $form.Show()
    [System.Windows.Forms.Application]::DoEvents()
    return @{ Form = $form; Label = $lbl; Bar = $bar; Pct = $pct }
}

function Invoke-UpdateFlow {
    param([switch]$Silent)
    $progressFile = Join-Path $DataDir 'update-progress.json'
    Remove-Item -LiteralPath $progressFile -Force -ErrorAction SilentlyContinue
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $script:PythonExe
    $psi.Arguments = '-m antigravity_plugin update --json --progress-file "' + $progressFile + '"'
    $psi.WorkingDirectory = $AppRoot
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.EnvironmentVariables['PYTHONPATH'] = (Join-Path $AppRoot 'src')
    $proc = New-Object System.Diagnostics.Process
    $proc.StartInfo = $psi
    $ui = $null
    try {
        [void]$proc.Start()
        $ui = Show-UpdateModal
        $lastPct = -1
        while (-not $proc.HasExited) {
            if (Test-Path -LiteralPath $progressFile) {
                try {
                    $j = Get-Content -LiteralPath $progressFile -Raw -Encoding UTF8 | ConvertFrom-Json
                    $pct = [int]$j.percent
                    if ($pct -lt 0) { $pct = 0 }
                    if ($pct -gt 100) { $pct = 100 }
                    if ($pct -ne $lastPct) {
                        $lastPct = $pct
                        $ui.Bar.Value = $pct
                        $ui.Pct.Text = ("{0}%" -f $pct)
                        if ($j.status) { $ui.Label.Text = [string]$j.status }
                    }
                } catch { }
            }
            [System.Windows.Forms.Application]::DoEvents()
            Start-Sleep -Milliseconds 120
        }
        $out = $proc.StandardOutput.ReadToEnd()
        $err = $proc.StandardError.ReadToEnd()
    } catch {
        Write-TrayLog ("Erro ao iniciar atualizacao: " + $_.Exception.Message)
        if ($ui) { try { $ui.Form.Close(); $ui.Form.Dispose() } catch { } }
        if (-not $Silent) { Show-Balloon -Title "$ProductName - atualizacao" -Message 'Nao foi possivel iniciar a atualizacao.' }
        return
    }
    try { $ui.Bar.Value = 100; $ui.Pct.Text = '100%'; [System.Windows.Forms.Application]::DoEvents(); Start-Sleep -Milliseconds 700 } catch { }
    try { $ui.Form.Close(); $ui.Form.Dispose() } catch { }
    $res = $null
    try { $res = $out | ConvertFrom-Json } catch { }
    if ($res -and $res.ok -and $res.updated) {
        Write-TrayLog ("Atualizacao aplicada: " + [string]$res.commit)
        Show-Balloon -Title "$ProductName - atualizado" -Message 'Atualizacao concluida. Reiniciando o servico...'
        Set-Service 'restart'
        Restart-WebServer
        $vbs = Join-Path $AppRoot 'tray\launch_tray.vbs'
        if (Test-Path -LiteralPath $vbs) {
            try { Start-Process -FilePath 'cmd.exe' -WindowStyle Hidden -ArgumentList '/c', ('timeout /t 2 /nobreak >nul & wscript "' + $vbs + '"') } catch { }
        }
        try { if ($script:NotifyIcon) { $script:NotifyIcon.Visible = $false; $script:NotifyIcon.Dispose() } } catch { }
        [Environment]::Exit(0)
        return
    }
    if ($res -and $res.ok -and -not $res.updated) {
        if (-not $Silent) { Show-Balloon -Title "$ProductName" -Message ([string]$res.message) }
    } elseif ($res -and $res.error) {
        Write-TrayLog ("Falha na atualizacao: " + [string]$res.error)
        if (-not $Silent) { Show-Balloon -Title "$ProductName - atualizacao" -Message ("Falha: " + [string]$res.error) }
    } else {
        Write-TrayLog ("Resposta inesperada do atualizador. err=" + $err)
    }
    Update-TrayState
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
    $item.Text = 'Atualizar sistema agora (GitHub)'
    $item.Add_Click({ Invoke-UpdateFlow })
    [void]$script:Menu.Items.Add($item)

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
    $item.Text = 'Sair'
    $item.Add_Click({
        try {
            if ($script:NotifyIcon) { $script:NotifyIcon.Visible = $false; $script:NotifyIcon.Dispose() }
            [System.Windows.Forms.Application]::Exit()
        } catch { }
        [Environment]::Exit(0)
    })
    [void]$script:Menu.Items.Add($item)

    $script:NotifyIcon.ContextMenuStrip = $script:Menu
    $script:NotifyIcon.Add_MouseClick({
        param($sender, $e)
        if ($e.Button -eq [System.Windows.Forms.MouseButtons]::Left) { Open-Ui }
    })
    $script:NotifyIcon.Add_BalloonTipClicked({ Open-Ui -Page 'notifications' })

    # garante proxy/servico e servidor da UI ao iniciar
    [void](Invoke-Cli -CliArgs @('ensure-server'))
    $st = Invoke-CliJson -CliArgs @('service', 'start', '--json')
    Update-TrayState
    $script:LastTrayHandle = [CanalQbTrayNative]::FindWindow('Shell_TrayWnd', $null)
    $script:NotifyIcon.Visible = $true
    Write-TrayLog "Systray iniciado (Startup=$Startup)"

    $timer = New-Object System.Windows.Forms.Timer
    $timer.Interval = 10000
    $timer.Add_Tick({
        try {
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

    # Atualizacao automatica: verifica apos 15s e depois a cada 6 horas
    $script:NextUpdateCheck = (Get-Date).AddSeconds(15)
    $updTimer = New-Object System.Windows.Forms.Timer
    $updTimer.Interval = 60000
    $updTimer.Add_Tick({
        try {
            if ((Get-Date) -lt $script:NextUpdateCheck) { return }
            $script:NextUpdateCheck = (Get-Date).AddHours(6)
            $chk = Invoke-CliJson -CliArgs @('update', '--check', '--json') -TimeoutMs 30000
            if ($chk -and $chk.ok -and $chk.update_available) {
                Write-TrayLog ("Nova atualizacao disponivel: " + [string]$chk.remote)
                Invoke-UpdateFlow
            }
        } catch { }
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
