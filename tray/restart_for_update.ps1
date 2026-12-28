#Requires -Version 5.1
<#
  Antigravity plugin canalqb - reinicio para atualizar (executado oculto).
  Chamado por tray/antigravity_tray.ps1 (Invoke-RestartForUpdate):
    1. aguarda a bandeja antiga (PID) terminar e liberar o mutex de instancia unica;
    2. encerra o servidor da interface (antigravity_plugin serve);
    3. executa "service restart --json" e "ensure-server" com o codigo novo;
    4. quando o servidor responde, limpa pending_restart (update --clear-pending --json);
    5. registra em log e relanca a bandeja via tray\launch_tray.vbs.
  Em qualquer falha registra em log e ainda tenta relancar a bandeja.
#>
param(
    [int]$WaitPid = 0,
    [string]$AppRoot = ''
)

$ErrorActionPreference = 'SilentlyContinue'
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
if (-not $AppRoot) { $AppRoot = Split-Path -Parent $ScriptDir }
$ProductName = 'Antigravity plugin canalqb'
$DataDir = if ($env:ANTIGRAVITY_PLUGIN_DATA_DIR) { $env:ANTIGRAVITY_PLUGIN_DATA_DIR } else { Join-Path $env:LOCALAPPDATA 'antigravity-plugin-canalqb' }
$LogsDir = Join-Path $DataDir 'logs'
if (-not (Test-Path -LiteralPath $LogsDir)) { New-Item -ItemType Directory -Path $LogsDir -Force | Out-Null }
$LogFile = Join-Path $LogsDir 'tray.log'

function Write-RestartLog([string]$Msg) {
    try {
        $line = (Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + " | $ProductName | restart: $Msg"
        Add-Content -LiteralPath $LogFile -Value $line -Encoding UTF8
    } catch { }
}

function Resolve-TrayPython {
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

function Invoke-PluginCli {
    param([string]$PythonExe, [string[]]$CliArgs, [int]$TimeoutMs = 120000)
    try {
        $psi = New-Object System.Diagnostics.ProcessStartInfo
        $psi.FileName = $PythonExe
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

function Wait-OldTrayExit {
    param([int]$ProcessId, [int]$TimeoutSeconds = 30)
    if ($ProcessId -le 0) { return $true }
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        $p = Get-Process -Id $ProcessId -ErrorAction SilentlyContinue
        if (-not $p) { return $true }
        Start-Sleep -Milliseconds 250
    }
    return $false
}

function Stop-UiServer {
    try {
        Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { $_.Name -match 'pythonw?\.exe' -and $_.CommandLine -match 'antigravity_plugin\s+serve' } | ForEach-Object {
            try { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue } catch { }
        }
    } catch { }
    Start-Sleep -Milliseconds 600
}

function Wait-UiServer {
    param([string]$Url, [int]$TimeoutSeconds = 30)
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        try {
            $resp = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 2 -ErrorAction Stop
            if ($resp -and $resp.StatusCode -ge 200 -and $resp.StatusCode -lt 500) { return $true }
        } catch { }
        Start-Sleep -Milliseconds 500
    }
    return $false
}

function Start-TrayAgain {
    $vbs = Join-Path $AppRoot 'tray\launch_tray.vbs'
    if (-not (Test-Path -LiteralPath $vbs)) {
        Write-RestartLog "launch_tray.vbs nao encontrado em $AppRoot\tray"
        return $false
    }
    try {
        Start-Process -FilePath 'wscript.exe' -ArgumentList ('"' + $vbs + '"') -WindowStyle Hidden | Out-Null
        return $true
    } catch {
        Write-RestartLog ("falha ao relancar bandeja: " + $_.Exception.Message)
        return $false
    }
}

$exitCode = 0
try {
    Write-RestartLog ("inicio (PID antigo=" + $WaitPid + ", raiz=" + $AppRoot + ")")
    if (-not (Wait-OldTrayExit -ProcessId $WaitPid -TimeoutSeconds 30)) {
        Write-RestartLog 'PID antigo ainda ativo apos 30s; seguindo mesmo assim.'
    }
    $python = Resolve-TrayPython
    if (-not $python) {
        Write-RestartLog 'Python nao encontrado; nao e possivel reiniciar o servico.'
        $exitCode = 2
    } else {
        Stop-UiServer
        $r1 = Invoke-PluginCli -PythonExe $python -CliArgs @('service', 'restart', '--json') -TimeoutMs 120000
        Write-RestartLog ("service restart code=" + $r1.Code + " out=" + ([string]$r1.Out).Trim() + " err=" + ([string]$r1.Err).Trim())
        $r2 = Invoke-PluginCli -PythonExe $python -CliArgs @('ensure-server') -TimeoutMs 120000
        Write-RestartLog ("ensure-server code=" + $r2.Code + " out=" + ([string]$r2.Out).Trim() + " err=" + ([string]$r2.Err).Trim())
        $url = 'http://127.0.0.1:50998/'
        $trimmed = ([string]$r2.Out).Trim()
        if ($trimmed -match '^https?://[0-9A-Za-z\.\-]+:\d+/?$') { $url = $trimmed }
        if (Wait-UiServer -Url $url -TimeoutSeconds 30) {
            Write-RestartLog ("servidor da interface respondeu em " + $url)
            $r3 = Invoke-PluginCli -PythonExe $python -CliArgs @('update', '--clear-pending', '--json') -TimeoutMs 60000
            Write-RestartLog ("clear-pending code=" + $r3.Code + " out=" + ([string]$r3.Out).Trim() + " err=" + ([string]$r3.Err).Trim())
        } else {
            Write-RestartLog ("servidor da interface nao respondeu em " + $url + "; pending_restart mantido")
        }
    }
} catch {
    Write-RestartLog ("erro inesperado: " + $_.Exception.Message)
    $exitCode = 1
}
try { [void](Start-TrayAgain) } catch { }
Write-RestartLog "fim"
exit $exitCode
