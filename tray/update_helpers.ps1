# Auxiliares da atualizacao automatica em segundo plano da bandeja.
# Dot-sourced por tray/antigravity_tray.ps1; todas as funcoes recebem parametros
# explicitos para poderem ser testadas isoladamente (tests/test_tray_update.py).

function Read-UpdateState {
    param([string]$Path)
    if (-not $Path) { return $null }
    try {
        if (-not (Test-Path -LiteralPath $Path)) { return $null }
        $raw = Get-Content -LiteralPath $Path -Raw -Encoding UTF8 -ErrorAction Stop
        if (-not $raw) { return $null }
        $obj = $raw | ConvertFrom-Json -ErrorAction Stop
        if ($obj) { return $obj }
    } catch { }
    return $null
}

function Test-UpdatePending {
    param($State)
    if (-not $State) { return $false }
    try {
        $p = $State.pending_restart
        if ($p -is [bool]) { return $p }
        if ($null -eq $p) { return $false }
        $s = ([string]$p).Trim().ToLowerInvariant()
        return ($s -eq 'true' -or $s -eq '1')
    } catch {
        return $false
    }
}

function Get-ShortCommit {
    param([string]$Commit)
    $c = ([string]$Commit).Trim()
    if ($c.Length -gt 7) { return $c.Substring(0, 7) }
    return $c
}

function Get-UpdateIntervalMinutes {
    $raw = $env:ANTIGRAVITY_UPDATE_INTERVAL_MINUTES
    $mins = 30
    if ($raw) {
        $parsed = 0
        if ([int]::TryParse(([string]$raw).Trim(), [ref]$parsed)) { $mins = $parsed }
    }
    if ($mins -lt 5) { $mins = 5 }
    if ($mins -gt 10080) { $mins = 10080 }
    return $mins
}

function Test-UpdateNotificationDue {
    param($State, [string]$Commit)
    if (-not (Test-UpdatePending -State $State)) { return $false }
    $c = ([string]$Commit).Trim()
    if (-not $c) { return $false }
    $notified = ''
    try { if ($State.notified_commit) { $notified = ([string]$State.notified_commit).Trim() } } catch { }
    return ($notified -ne $c)
}

function Get-UpdateProgressPath {
    param([string]$DataDir)
    return (Join-Path $DataDir 'update-progress.json')
}

function Get-UpdateProcessArguments {
    param([string]$ProgressFile)
    if ($ProgressFile) {
        return ('-m antigravity_plugin update --json --progress-file "' + [string]$ProgressFile + '"')
    }
    return '-m antigravity_plugin update --json'
}

function Get-UpdateRestartArguments {
    param([int]$WaitPid, [string]$HelperPath)
    return ('-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "' + [string]$HelperPath + '" -WaitPid ' + [int]$WaitPid)
}

function Start-UpdateProcess {
    param([string]$PythonExe, [string]$AppRoot, [string]$ProgressFile)
    try {
        if (-not $PythonExe) { return $null }
        if (-not (Test-Path -LiteralPath $PythonExe)) { return $null }
        $psi = New-Object System.Diagnostics.ProcessStartInfo
        $psi.FileName = $PythonExe
        $psi.Arguments = Get-UpdateProcessArguments -ProgressFile $ProgressFile
        $psi.WorkingDirectory = $AppRoot
        $psi.UseShellExecute = $false
        $psi.CreateNoWindow = $true
        $psi.RedirectStandardOutput = $true
        $psi.RedirectStandardError = $true
        $psi.EnvironmentVariables['PYTHONPATH'] = (Join-Path $AppRoot 'src')
        $proc = New-Object System.Diagnostics.Process
        $proc.StartInfo = $psi
        [void]$proc.Start()
        return $proc
    } catch {
        return $null
    }
}

function Read-UpdateProcessResult {
    param($Process)
    $out = ''
    $err = ''
    $code = -1
    try {
        if ($Process) {
            $out = $Process.StandardOutput.ReadToEnd()
            $err = $Process.StandardError.ReadToEnd()
            $code = [int]$Process.ExitCode
        }
    } catch { }
    $res = $null
    if ($out) {
        try { $res = $out | ConvertFrom-Json -ErrorAction Stop } catch { $res = $null }
    }
    return @{ Result = $res; Out = $out; Err = $err; Code = $code }
}
