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
    $mins = 720
    if ($raw) {
        $parsed = 0
        if ([int]::TryParse(([string]$raw).Trim(), [ref]$parsed)) { $mins = $parsed }
    }
    if ($mins -lt 5) { $mins = 5 }
    if ($mins -gt 10080) { $mins = 10080 }
    return $mins
}

function ConvertTo-SnoozeDate {
    param($Value)
    if ($null -eq $Value) { return $null }
    if ($Value -is [DateTimeOffset]) { return $Value }
    if ($Value -is [DateTime]) { return [DateTimeOffset]$Value }
    $s = ([string]$Value).Trim()
    if (-not $s) { return $null }
    $dto = [DateTimeOffset]::MinValue
    if ([DateTimeOffset]::TryParse($s, [System.Globalization.CultureInfo]::InvariantCulture, [System.Globalization.DateTimeStyles]::RoundtripKind, [ref]$dto)) { return $dto }
    $dt = [DateTime]::MinValue
    if ([DateTime]::TryParse($s, [System.Globalization.CultureInfo]::InvariantCulture, [System.Globalization.DateTimeStyles]::RoundtripKind, [ref]$dt)) { return [DateTimeOffset]$dt }
    return $null
}

function Test-UpdateSnoozeActive {
    param($State, $Now = (Get-Date))
    if (-not $State) { return $false }
    try {
        $raw = $null
        $prop = $State.PSObject.Properties['snooze_until']
        if ($prop) { $raw = $prop.Value }
        $until = ConvertTo-SnoozeDate -Value $raw
        if ($null -eq $until) { return $false }
        $nowDto = ConvertTo-SnoozeDate -Value $Now
        if ($null -eq $nowDto) { $nowDto = [DateTimeOffset]::Now }
        return ($until -gt $nowDto)
    } catch {
        return $false
    }
}

function Write-UpdateStateFile {
    param([string]$Path, $Object)
    if (-not $Path -or $null -eq $Object) { return $false }
    try {
        $dir = Split-Path -Parent $Path
        if ($dir -and -not (Test-Path -LiteralPath $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
        $json = ($Object | ConvertTo-Json -Depth 6)
        $tmp = $Path + '.tray.tmp'
        [System.IO.File]::WriteAllText($tmp, $json, (New-Object System.Text.UTF8Encoding($false)))
        Move-Item -LiteralPath $tmp -Destination $Path -Force -ErrorAction Stop
        return $true
    } catch {
        return $false
    }
}

function Set-UpdateSnooze {
    param([string]$Path, [double]$Hours = 2, $Until = $null)
    if (-not $Path) { return $null }
    try {
        $obj = Read-UpdateState -Path $Path
        if (-not $obj) { $obj = [pscustomobject]@{} }
        $target = $Until
        if ($null -eq $target) { $target = (Get-Date).AddHours($Hours) }
        $dto = ConvertTo-SnoozeDate -Value $target
        if ($null -eq $dto) { $dto = [DateTimeOffset]::Now.AddHours($Hours) }
        $iso = $dto.ToString('o')
        if ($obj.PSObject.Properties['snooze_until']) { $obj.snooze_until = $iso }
        else { $obj | Add-Member -NotePropertyName 'snooze_until' -NotePropertyValue $iso -Force }
        if (Write-UpdateStateFile -Path $Path -Object $obj) { return $iso }
    } catch { }
    return $null
}

function Clear-UpdateSnooze {
    param([string]$Path)
    if (-not $Path) { return $false }
    try {
        if (-not (Test-Path -LiteralPath $Path)) { return $false }
        $obj = Read-UpdateState -Path $Path
        if (-not $obj) { return $false }
        $prop = $obj.PSObject.Properties['snooze_until']
        if (-not $prop) { return $false }
        $obj.PSObject.Properties.Remove('snooze_until')
        return (Write-UpdateStateFile -Path $Path -Object $obj)
    } catch {
        return $false
    }
}

function Test-UpdateNotificationDue {
    param($State, [string]$Commit, $Now = (Get-Date))
    if (-not (Test-UpdatePending -State $State)) { return $false }
    if (Test-UpdateSnoozeActive -State $State -Now $Now) { return $false }
    $c = ([string]$Commit).Trim()
    if (-not $c) { return $false }
    $notified = ''
    try { if ($State.notified_commit) { $notified = ([string]$State.notified_commit).Trim() } } catch { }
    if ($notified -ne $c) { return $true }
    # Se o usuario adiou (snooze expirado), volta a perguntar depois das 2 horas.
    try { if ($State.PSObject.Properties['snooze_until'] -and $State.snooze_until) { return $true } } catch { }
    return $false
}

function Get-UpdateSnoozeHours {
    return 2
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
