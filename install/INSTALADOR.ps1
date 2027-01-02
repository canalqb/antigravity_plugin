#Requires -Version 5.1
<#
.SYNOPSIS
    Instalador do "Antigravity plugin canalqb" (systray + gerenciador de provedores/modelos/tokens
    + proxy local do Antigravity IDE em http://127.0.0.1:50999).

.DESCRIPTION
    Instalacao por usuario (sem administrador). Valida/instala pre-requisitos pelo winget quando
    disponivel (Node.js 22.13+, Git, Python 3.10+), prepara/compila o complemento antigravity-add-model
    quando necessario, fecha o Antigravity IDE de forma segura se estiver aberto, aplica o ajuste do
    IDE, copia o plugin de forma atomica para %LOCALAPPDATA%\Programs\antigravity-plugin-canalqb,
    integra automaticamente os agentes detectados, cria o icone da systray, atalhos, registro em
    "Aplicativos instalados", "Iniciar com o Windows" e abre o painel pronto para uso.

.PARAMETER Port
    Porta de acesso do proxy (padrao 50999). Tambem aceita /PORT=NNNNN na linha de comando.

.PARAMETER Silent
    Instalacao silenciosa e totalmente automatica (tambem aceita /SILENT).

.PARAMETER DesktopShortcut
    Cria atalho na Area de Trabalho (alem do Menu Iniciar).

.PARAMETER NoDeps
    Nao tenta instalar pre-requisitos ausentes via winget (apenas valida e orienta).

.PARAMETER NoLaunch
    Nao inicia o systray/servico ao final.

.PARAMETER NoBrowser
    Nao abre o navegador automaticamente ao concluir a instalacao.

.PARAMETER VerboseLog
    Exibe a saida completa de comandos externos (winget, git, npm) no console alem do log.

.PARAMETER Uninstall
    Desinstala o plugin (mantem dados do usuario por padrao).

.PARAMETER RemoveData
    Com -Uninstall: remove tambem %LOCALAPPDATA%\antigravity-plugin-canalqb.

.PARAMETER Repair
    Reinstala os arquivos e recompila o complemento preservando dados e credenciais.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\INSTALADOR.ps1

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\INSTALADOR.ps1 -Silent -Port 51001 -DesktopShortcut

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\INSTALADOR.ps1 -Uninstall -RemoveData
#>
[CmdletBinding()]
param(
    [string]$InstallDir = (Join-Path $env:LOCALAPPDATA 'Programs\antigravity-plugin-canalqb'),
    [string]$DataDir = (Join-Path $env:LOCALAPPDATA 'antigravity-plugin-canalqb'),
    [string]$AddonPath = '',
    [string]$AddonDataDir = (Join-Path $HOME '.gemini\antigravity'),
    [int]$Port = 50999,
    [switch]$Silent,
    [switch]$DesktopShortcut,
    [switch]$NoDeps,
    [switch]$NoLaunch,
    [switch]$NoBrowser,
    [switch]$SkipModules,
    [switch]$VerboseLog,
    [switch]$Uninstall,
    [switch]$RemoveData,
    [switch]$Repair
)

$ErrorActionPreference = 'Stop'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }

# Aceita flags legadas /SILENT e /PORT=NNNNN
foreach ($a in $args) {
    if ($a -match '^/SILENT$' -or $a -match '^-Silent$') { $Silent = $true }
    if ($a -match '^/PORT=(\d+)$') { $Port = [int]$Matches[1] }
}

$ProductName = 'Antigravity plugin canalqb'
$AppId = 'antigravity-plugin-canalqb'
$Publisher = 'CanalQb'
$SiteUrl = 'https://antigravity.canalqb.com.br/'
$RepoRoot = Split-Path -Parent $PSScriptRoot
$VersionFile = Join-Path $RepoRoot 'VERSION'
$Version = '1.0.0'
if (Test-Path -LiteralPath $VersionFile) { $Version = (Get-Content -LiteralPath $VersionFile -Raw).Trim() }
$script:Stopwatch = [System.Diagnostics.Stopwatch]::StartNew()
$script:TotalSteps = 10
$script:CurrentStep = 0

# --- Bootstrap: permite executar este PS1 baixado sozinho pelo site oficial ---
if (-not $Uninstall -and -not (Test-Path -LiteralPath (Join-Path $RepoRoot 'src\antigravity_plugin\__main__.py'))) {
    $bsCanRewrite = $true
    try { $null = [Console]::CursorTop } catch { $bsCanRewrite = $false }
    function Write-BootstrapLine([int]$Pct, [string]$Status) {
        $barLen = 30
        $filled = [int][Math]::Round(($Pct / 100.0) * $barLen)
        $bar = ('█' * $filled) + ('░' * ($barLen - $filled))
        $w = 78
        try { $w = [Math]::Max(60, [Console]::WindowWidth - 2) } catch { }
        $l1 = ("  [{0}] {1,3}%  ·  Preparando instalador" -f $bar, $Pct)
        $l2 = ("  Instalando: {0}" -f $Status)
        if ($l1.Length -gt $w) { $l1 = $l1.Substring(0, $w - 3) + '...' }
        if ($l2.Length -gt $w) { $l2 = $l2.Substring(0, $w - 3) + '...' }
        if ($bsCanRewrite) {
            if ($null -eq $script:BsTop) {
                Write-Host ''
                $script:BsTop = [Console]::CursorTop
                Write-Host ''
                Write-Host ''
            }
            try {
                [Console]::SetCursorPosition(0, $script:BsTop)
                Write-Host ($l1.PadRight($w)) -ForegroundColor Cyan -NoNewline
                [Console]::SetCursorPosition(0, $script:BsTop + 1)
                Write-Host ($l2.PadRight($w)) -ForegroundColor Gray -NoNewline
            } catch {
                $script:bsCanRewrite = $false
                Write-Host $l1 -ForegroundColor Cyan
                Write-Host $l2 -ForegroundColor Gray
            }
        } else {
            Write-Host ("[{0,3}%] {1}" -f $Pct, $Status) -ForegroundColor Cyan
        }
    }
    $zipUrl = 'https://antigravity.canalqb.com.br/antigravity_plugin.zip'
    $tmpRoot = Join-Path $env:TEMP ('antigravity-plugin-bootstrap-' + [Guid]::NewGuid().ToString('N').Substring(0, 8))
    $exitCode = 1
    try {
        New-Item -ItemType Directory -Path $tmpRoot -Force | Out-Null
        $zip = Join-Path $tmpRoot 'repo.zip'
        try { [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 } catch { }
        $downloaded = $false
        $lastErr = ''
        for ($attempt = 1; $attempt -le 3; $attempt++) {
            try {
                Write-BootstrapLine -Pct (15 * $attempt) -Status ("Baixando pacote oficial (tentativa {0}/3)..." -f $attempt)
                $prevProg = $ProgressPreference
                $ProgressPreference = 'SilentlyContinue'
                try { Invoke-WebRequest -Uri $zipUrl -OutFile $zip -UseBasicParsing -TimeoutSec 120 } finally { $ProgressPreference = $prevProg }
                if ((Test-Path -LiteralPath $zip) -and ((Get-Item -LiteralPath $zip).Length -gt 1024)) {
                    $downloaded = $true
                    break
                }
            } catch {
                $lastErr = $_.Exception.Message
                if ($attempt -lt 3) { Start-Sleep -Seconds (2 * $attempt) }
            }
        }
        if (-not $downloaded) { throw ("Download falhou após 3 tentativas: " + $lastErr) }
        Write-BootstrapLine -Pct 75 -Status 'Extraindo arquivos do pacote oficial...'
        $prevProg = $ProgressPreference
        $ProgressPreference = 'SilentlyContinue'
        try { Expand-Archive -LiteralPath $zip -DestinationPath $tmpRoot -Force } finally { $ProgressPreference = $prevProg }
        $extracted = Get-ChildItem -Path $tmpRoot -Directory | Where-Object { Test-Path (Join-Path $_.FullName 'install\INSTALADOR.ps1') } | Select-Object -First 1
        if (-not $extracted) { throw 'Estrutura do pacote de instalação não reconhecida.' }
        $reArgs = @()
        foreach ($kv in $PSBoundParameters.GetEnumerator()) {
            if ($kv.Value -is [switch]) { if ($kv.Value.IsPresent) { $reArgs += ('-' + $kv.Key) } }
            else { $reArgs += ('-' + $kv.Key); $reArgs += [string]$kv.Value }
        }
        foreach ($a in $args) { $reArgs += [string]$a }
        Write-BootstrapLine -Pct 100 -Status 'Iniciando instalador...'
        if ($bsCanRewrite -and $null -ne $script:BsTop) {
            try {
                $wClear = [Math]::Max(60, [Console]::WindowWidth - 2)
                [Console]::SetCursorPosition(0, $script:BsTop)
                Write-Host (' ' * $wClear) -NoNewline
                [Console]::SetCursorPosition(0, $script:BsTop + 1)
                Write-Host (' ' * $wClear) -NoNewline
                [Console]::SetCursorPosition(0, $script:BsTop)
            } catch { Write-Host '' }
        }
        & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $extracted.FullName 'install\INSTALADOR.ps1') @reArgs
        $exitCode = $LASTEXITCODE
    } catch {
        if ($bsCanRewrite -and $null -ne $script:BsTop) {
            try { [Console]::SetCursorPosition(0, $script:BsTop + 2) } catch { }
        }
        Write-Host ''
        Write-Host ("  [ERRO] Falha no bootstrap: " + $_.Exception.Message) -ForegroundColor Red
        Write-Host ("  Baixe manualmente " + $zipUrl + " e execute install\INSTALADOR.ps1.") -ForegroundColor Yellow
        $exitCode = 1
    } finally {
        if (Test-Path -LiteralPath $tmpRoot) {
            Remove-Item -LiteralPath $tmpRoot -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
    exit $exitCode
}

$helpersFile = Join-Path $PSScriptRoot 'install_helpers.ps1'
if (-not (Test-Path -LiteralPath $helpersFile)) {
    Write-Host '[ERRO] install_helpers.ps1 não encontrado ao lado do instalador. Baixe o pacote completo e tente novamente.' -ForegroundColor Red
    exit 1
}
. $helpersFile
$script:ReopenStatePath = Join-Path $DataDir 'install-reopen.json'

if ($Uninstall -and $RemoveData) {
    $InstallLog = Join-Path $env:TEMP 'antigravity-plugin-uninstall.log'
} else {
    $LogsDir = Join-Path $DataDir 'logs'
    if (-not (Test-Path -LiteralPath $LogsDir)) { New-Item -ItemType Directory -Path $LogsDir -Force | Out-Null }
    $InstallLog = Join-Path $LogsDir 'install.log'
}

# ===========================================================================
# INTERFACE VISUAL E LOGS
# ===========================================================================
function Get-ElapsedText {
    $ts = $script:Stopwatch.Elapsed
    return ('{0:00}:{1:00}' -f [int][Math]::Floor($ts.TotalMinutes), $ts.Seconds)
}

function Write-Log([string]$Msg) {
    try { Add-Content -LiteralPath $InstallLog -Value ((Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + ' | ' + $Msg) -Encoding UTF8 } catch { }
}

function Show-Banner {
    param([string]$Subtitle, [System.Collections.IDictionary]$Meta = @{})
    $w = 66
    $line = '─' * $w
    Write-Host ''
    Write-Host ('┌' + $line + '┐') -ForegroundColor Cyan
    $title = "  $ProductName  v$Version"
    if ($title.Length -lt $w) { $title = $title.PadRight($w) }
    Write-Host ('│' + $title.Substring(0, $w) + '│') -ForegroundColor Cyan
    $sub = "  $Subtitle"
    if ($sub.Length -lt $w) { $sub = $sub.PadRight($w) }
    Write-Host ('│' + $sub.Substring(0, $w) + '│') -ForegroundColor DarkCyan
    if ($Meta.Count -gt 0) {
        Write-Host ('├' + $line + '┤') -ForegroundColor DarkCyan
        foreach ($k in $Meta.Keys) {
            $txt = ('  {0,-12}: {1}' -f $k, [string]$Meta[$k])
            if ($txt.Length -gt $w) { $txt = $txt.Substring(0, $w - 3) + '...' }
            Write-Host ('│' + $txt.PadRight($w) + '│') -ForegroundColor Gray
        }
    }
    Write-Host ('└' + $line + '┘') -ForegroundColor Cyan
}

$script:ProgressActive = $false
$script:ProgressTop = -1
$script:ProgressCanRewrite = $false
$script:ProgressPct = 0
$script:ProgressDetail = ''
$script:ProgressStepTitle = ''
$script:InstallWarnings = New-Object System.Collections.Generic.List[string]
$script:InstallModulesSummary = ''
$script:InstallAgentsSummary = ''

function Get-ConsoleSafeWidth {
    try { return [Math]::Max(64, [Console]::WindowWidth - 2) } catch { return 78 }
}

function Init-InstallProgress {
    if ($VerboseLog) { $script:ProgressActive = $false; return }
    $script:ProgressCanRewrite = $true
    try {
        $null = [Console]::CursorTop
        $null = [Console]::WindowWidth
    } catch {
        $script:ProgressCanRewrite = $false
    }
    $script:ProgressActive = $true
    if ($script:ProgressCanRewrite) {
        try { [Console]::CursorVisible = $false } catch { }
        Write-Host ''
        $script:ProgressTop = [Console]::CursorTop
        # Reserva exatamente 2 linhas: [linha 0 = barra de progresso] e [linha 1 = item em instalacao]
        Write-Host ''
        Write-Host ''
        try {
            if ($script:ProgressTop + 1 -ge [Console]::BufferHeight) {
                $script:ProgressTop = [Math]::Max(0, [Console]::CursorTop - 2)
            }
        } catch { }
    }
}

function Update-InstallProgress {
    param(
        [int]$Percent = -1,
        [string]$Detail = '',
        [string]$Spinner = '',
        [string]$DetailColor = 'Gray'
    )
    if ($Percent -ge 0) { $script:ProgressPct = [Math]::Max(0, [Math]::Min(100, $Percent)) }
    if ($Detail) { $script:ProgressDetail = $Detail }
    if (-not $script:ProgressActive) { return }

    $barLen = 30
    $filled = [int][Math]::Round(($script:ProgressPct / 100.0) * $barLen)
    $bar = ('█' * $filled) + ('░' * ($barLen - $filled))
    $stepLabel = if ($script:CurrentStep -gt 0) { ("Etapa {0}/{1}" -f $script:CurrentStep, $script:TotalSteps) } else { 'Preparando' }
    $line1 = ("  [{0}] {1,3}%  ·  {2}  ·  {3}" -f $bar, $script:ProgressPct, $stepLabel, (Get-ElapsedText))
    $prefix = if ($Spinner) { ("  [{0}] Instalando: " -f $Spinner) } else { '  Instalando: ' }
    $line2 = $prefix + $(if ($script:ProgressDetail) { $script:ProgressDetail } else { $script:ProgressStepTitle })

    $w = Get-ConsoleSafeWidth
    if ($line1.Length -gt $w) { $line1 = $line1.Substring(0, $w - 3) + '...' }
    if ($line2.Length -gt $w) { $line2 = $line2.Substring(0, $w - 3) + '...' }

    if ($script:ProgressCanRewrite -and $script:ProgressTop -ge 0) {
        try {
            [Console]::SetCursorPosition(0, $script:ProgressTop)
            Write-Host ($line1.PadRight($w)) -ForegroundColor Cyan -NoNewline
            [Console]::SetCursorPosition(0, $script:ProgressTop + 1)
            Write-Host ($line2.PadRight($w)) -ForegroundColor $DetailColor -NoNewline
            return
        } catch {
            $script:ProgressCanRewrite = $false
        }
    }
    if (-not $Spinner) {
        Write-Host ("[{0,3}%] {1} — {2}" -f $script:ProgressPct, $stepLabel, $script:ProgressDetail) -ForegroundColor Cyan
    }
}

function Finish-InstallProgress {
    param([string]$FinalMessage = 'Instalação concluída!')
    if ($script:ProgressActive) {
        Update-InstallProgress -Percent 100 -Detail $FinalMessage -DetailColor 'Green'
        if ($script:ProgressCanRewrite -and $script:ProgressTop -ge 0) {
            try {
                [Console]::SetCursorPosition(0, $script:ProgressTop + 2)
                Write-Host ''
            } catch { Write-Host '' }
        }
        $script:ProgressActive = $false
    }
    try { [Console]::CursorVisible = $true } catch { }
}

function Write-Step {
    param([int]$Number, [int]$Total, [string]$Title)
    $script:CurrentStep = $Number
    $script:ProgressStepTitle = $Title
    $pct = [int][Math]::Min(99, [Math]::Round((($Number - 1) / [Math]::Max(1, $Total)) * 100) + 4)
    if ($Number -ge $Total) { $pct = 96 }
    Write-Log ("== Etapa {0}/{1}: {2}" -f $Number, $Total, $Title)
    if ($script:ProgressActive) {
        Update-InstallProgress -Percent $pct -Detail $Title -DetailColor 'Gray'
    } else {
        $filled = [int][Math]::Round(($pct / 100.0) * 20)
        $bar = ('█' * $filled) + ('░' * (20 - $filled))
        Write-Host ''
        Write-Host ("[{0}] {1,3}%  Etapa {2}/{3} · {4}  ({5})" -f $bar, $pct, $Number, $Total, $Title, (Get-ElapsedText)) -ForegroundColor Cyan
    }
}

function Write-Ok([string]$Msg) {
    Write-Log "[ok] $Msg"
    if ($script:ProgressActive) {
        Update-InstallProgress -Detail $Msg -DetailColor 'Green'
    } else {
        Write-Host "  [OK] $Msg" -ForegroundColor Green
    }
}
function Write-Info([string]$Msg) {
    Write-Log "[info] $Msg"
    if ($script:ProgressActive) {
        Update-InstallProgress -Detail $Msg -DetailColor 'Gray'
    } else {
        Write-Host "  [..] $Msg" -ForegroundColor Gray
    }
}
function Write-Aviso([string]$Msg) {
    Write-Log "[aviso] $Msg"
    try { [void]$script:InstallWarnings.Add($Msg) } catch { }
    if ($script:ProgressActive) {
        Update-InstallProgress -Detail $Msg -DetailColor 'Yellow'
    } else {
        Write-Host "  [!!] $Msg" -ForegroundColor Yellow
    }
}
function Fail([string]$Msg) {
    try {
        if ($script:ProgressActive -and $script:ProgressCanRewrite -and $script:ProgressTop -ge 0) {
            Update-InstallProgress -Detail ("Erro: " + $Msg) -DetailColor 'Red'
            [Console]::SetCursorPosition(0, $script:ProgressTop + 2)
        }
    } catch { }
    try { [Console]::CursorVisible = $true } catch { }
    $script:ProgressActive = $false
    try {
        if ($script:ReopenStatePath) { [void](Restore-ClosedApps -StatePath $script:ReopenStatePath) }
    } catch { }
    Write-Host ''
    Write-Host "  [ERRO] $Msg" -ForegroundColor Red
    Write-Host "  Log completo: $InstallLog" -ForegroundColor DarkGray
    Write-Log "[ERRO] $Msg"
    exit 1
}

# Executa comando nativo (git/npm/node/winget) com spinner limpo no console,
# registrando toda a saida no log e exibindo as ultimas linhas somente em falha
# (ou em tempo real quando -VerboseLog estiver ativo).
function Invoke-Native {
    param(
        [Parameter(Mandatory = $true)][string]$FilePath,
        [string[]]$Arguments = @(),
        [string]$WorkDir = '',
        [string]$Label = '',
        [int]$TimeoutSeconds = 600
    )
    $argParts = @()
    foreach ($a in $Arguments) {
        if ($a -match '[\s"]') { $argParts += ('"' + ($a -replace '"', '\"') + '"') }
        else { $argParts += $a }
    }
    $argLine = ($argParts -join ' ')
    Write-Log ("[cmd] $FilePath $argLine" + $(if ($WorkDir) { " (cwd=$WorkDir)" } else { '' }))

    if ($VerboseLog -or -not $Label) {
        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        $pushed = $false
        try {
            if ($WorkDir) { Push-Location -LiteralPath $WorkDir; $pushed = $true }
            & $FilePath @Arguments 2>&1 | ForEach-Object {
                $line = [string]$_
                Write-Log ('  ' + $line)
                if ($VerboseLog) { Write-Host ('    ' + $line) -ForegroundColor DarkGray }
            }
            $code = $LASTEXITCODE
            if ($null -eq $code) { $code = 0 }
            return [int]$code
        } finally {
            if ($pushed) { Pop-Location }
            $ErrorActionPreference = $prevEap
        }
    }

    $tmpOut = Join-Path $env:TEMP ('apc-out-' + [Guid]::NewGuid().ToString('N').Substring(0, 8) + '.log')
    $tmpErr = Join-Path $env:TEMP ('apc-err-' + [Guid]::NewGuid().ToString('N').Substring(0, 8) + '.log')
    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    $canRewrite = $true
    try { $null = [Console]::CursorLeft } catch { $canRewrite = $false }
    try {
        $spArgs = @{
            FilePath               = $FilePath
            RedirectStandardOutput = $tmpOut
            RedirectStandardError  = $tmpErr
            WindowStyle            = 'Hidden'
            PassThru               = $true
        }
        if ($argLine) { $spArgs['ArgumentList'] = $argLine }
        if ($WorkDir) { $spArgs['WorkingDirectory'] = $WorkDir }
        $proc = Start-Process @spArgs
        $frames = @('|', '/', '-', '\')
        $idx = 0
        if ($script:ProgressActive) {
            Update-InstallProgress -Detail ("{0}..." -f $Label) -Spinner $frames[0] -DetailColor 'DarkCyan'
        } elseif (-not $canRewrite) {
            Write-Host ("  [..] {0}..." -f $Label) -ForegroundColor Gray
        }
        while (-not $proc.HasExited) {
            if ($sw.Elapsed.TotalSeconds -gt $TimeoutSeconds) {
                try { Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue } catch { }
                throw ("Tempo limite de ${TimeoutSeconds}s excedido em: $Label")
            }
            if ($script:ProgressActive) {
                Update-InstallProgress -Detail ("{0}... ({1:0}s)" -f $Label, $sw.Elapsed.TotalSeconds) -Spinner $frames[$idx % 4] -DetailColor 'DarkCyan'
                $idx++
            } elseif ($canRewrite) {
                $msg = ("`r  [{0}] {1}... ({2:0.0}s)   " -f $frames[$idx % 4], $Label, $sw.Elapsed.TotalSeconds)
                Write-Host -NoNewline $msg -ForegroundColor DarkCyan
                $idx++
            }
            Start-Sleep -Milliseconds 140
        }
        $proc.WaitForExit()
        $code = [int]$proc.ExitCode
        $sw.Stop()
        $combined = @()
        if (Test-Path -LiteralPath $tmpOut) { $combined += @(Get-Content -LiteralPath $tmpOut -ErrorAction SilentlyContinue) }
        if (Test-Path -LiteralPath $tmpErr) { $combined += @(Get-Content -LiteralPath $tmpErr -ErrorAction SilentlyContinue) }
        foreach ($l in $combined) { Write-Log ('  ' + $l) }
        if (-not $script:ProgressActive -and $canRewrite) {
            $clear = "`r" + (' ' * 76) + "`r"
            Write-Host -NoNewline $clear
        }
        if ($code -eq 0) {
            Write-Ok ("{0} ({1:0.1}s)" -f $Label, $sw.Elapsed.TotalSeconds)
        } else {
            Write-Aviso ("{0} retornou codigo {1} ({2:0.1}s)" -f $Label, $code, $sw.Elapsed.TotalSeconds)
            if (-not $script:ProgressActive) {
                $tail = @($combined | Where-Object { $_ -and $_.Trim() -ne '' } | Select-Object -Last 12)
                foreach ($tl in $tail) { Write-Host ('    ' + $tl) -ForegroundColor DarkYellow }
            }
        }
        return $code
    } finally {
        Remove-Item -LiteralPath $tmpOut -Force -ErrorAction SilentlyContinue
        Remove-Item -LiteralPath $tmpErr -Force -ErrorAction SilentlyContinue
    }
}

# ===========================================================================
# UTILITARIOS DE AMBIENTE E PROCESSOS
# ===========================================================================
function Test-Cmd([string]$Name) { return [bool](Get-Command $Name -ErrorAction SilentlyContinue) }

function Refresh-Path {
    $m = [Environment]::GetEnvironmentVariable('Path', 'Machine')
    $u = [Environment]::GetEnvironmentVariable('Path', 'User')
    $env:Path = (($m, $u) -join ';')
}

function Add-UserPath([string]$Dir) {
    if (-not $Dir -or -not (Test-Path -LiteralPath $Dir)) { return }
    $up = [Environment]::GetEnvironmentVariable('Path', 'User')
    if ($null -eq $up) { $up = '' }
    $parts = @($up -split ';' | Where-Object { $_ -and $_.Trim() -ne '' })
    $found = $false
    foreach ($p in $parts) { if ($p.TrimEnd('\').ToLower() -eq $Dir.TrimEnd('\').ToLower()) { $found = $true; break } }
    if (-not $found) {
        $new = $Dir
        if ($up.Trim().Length -gt 0) { $new = $up.TrimEnd(';') + ';' + $Dir }
        [Environment]::SetEnvironmentVariable('Path', $new, 'User')
        Write-Ok "PATH do usuário atualizado: + $Dir"
    }
    if (-not (($env:Path -split ';') -contains $Dir)) { $env:Path = $env:Path.TrimEnd(';') + ';' + $Dir }
}

function Test-ValidPort([int]$Candidate) {
    if ($Candidate -lt 1024 -or $Candidate -gt 65535) { return $false }
    if ($Candidate -in @(11434, 50998)) { return $false }
    return $true
}

function Test-PortInUse([int]$PortNum) {
    try {
        $client = New-Object System.Net.Sockets.TcpClient
        $ar = $client.BeginConnect('127.0.0.1', $PortNum, $null, $null)
        $connected = $ar.AsyncWaitHandle.WaitOne(250, $false)
        if ($connected -and $client.Connected) { $client.EndConnect($ar); $client.Close(); return $true }
        $client.Close()
    } catch { }
    return $false
}

function Invoke-Winget([string]$Id, [string]$Friendly) {
    if ($NoDeps) { Write-Aviso "$Friendly ausente e -NoDeps foi usado."; return $false }
    if (-not (Test-Cmd 'winget')) { Write-Aviso "$Friendly ausente e winget não está disponível. Instale manualmente."; return $false }
    $code = Invoke-Native -FilePath 'winget' -Arguments @('install', '--id', $Id, '-e', '--accept-package-agreements', '--accept-source-agreements', '--silent') -Label ("Instalando $Friendly via winget")
    Refresh-Path
    return ($code -eq 0)
}

function Get-PythonExe {
    $candidates = New-Object System.Collections.Generic.List[string]
    $cmd = Get-Command python -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($cmd -and $cmd.Source) { $candidates.Add($cmd.Source) }
    # Descobre dinamicamente instalacoes Python 3.10+ (Python315..310 e pythoncore)
    $roots = @(
        (Join-Path $env:LOCALAPPDATA 'Programs\Python'),
        (Join-Path $env:LOCALAPPDATA 'Python'),
        'C:\Program Files'
    )
    foreach ($r in $roots) {
        if (-not (Test-Path -LiteralPath $r)) { continue }
        $binPy = Join-Path $r 'bin\python.exe'
        if (Test-Path -LiteralPath $binPy) { $candidates.Add($binPy) }
        Get-ChildItem -LiteralPath $r -Directory -ErrorAction SilentlyContinue |
            Where-Object { $_.Name -match '^(Python3\d+|pythoncore-3\.\d+)' } |
            Sort-Object Name -Descending |
            ForEach-Object {
                $exe = Join-Path $_.FullName 'python.exe'
                if (Test-Path -LiteralPath $exe) { $candidates.Add($exe) }
            }
    }
    foreach ($c in ($candidates | Select-Object -Unique)) {
        if (-not (Test-Path -LiteralPath $c)) { continue }
        if ($c -match 'WindowsApps\\python\.exe$') { continue }
        try {
            $v = (& $c --version 2>&1 | Out-String).Trim()
            if ($v -match 'Python\s+3\.(\d+)' -and ([int]$Matches[1] -ge 10)) {
                Add-UserPath (Split-Path -Parent $c)
                return @{ Path = $c; Version = $v }
            }
        } catch { }
    }
    return $null
}

function Ensure-Uv {
    if (Test-Cmd 'uv') {
        $uvExe = (Get-Command uv -ErrorAction SilentlyContinue | Select-Object -First 1).Source
        $uvVer = ''
        try { $uvVer = ((& $uvExe --version 2>&1 | Out-String).Trim() -replace '^uv\s+', '') } catch { }
        Write-Ok ("uv " + $uvVer)
        return $true
    }
    Write-Info 'uv ausente. Instalando Astral uv (gerenciador de ferramentas Python dos modulos)...'
    [void](Invoke-Winget -Id 'astral-sh.uv' -Friendly 'Astral uv')
    if (-not (Test-Cmd 'uv')) {
        try {
            $uvDir = Join-Path $DataDir 'tools\uv'
            if (-not (Test-Path -LiteralPath $uvDir)) { New-Item -ItemType Directory -Path $uvDir -Force | Out-Null }
            $uvZip = Join-Path $uvDir 'uv.zip'
            $uvUrl = 'https://github.com/astral-sh/uv/releases/latest/download/uv-x86_64-pc-windows-msvc.zip'
            $prevProg = $ProgressPreference
            $ProgressPreference = 'SilentlyContinue'
            try { Invoke-WebRequest -Uri $uvUrl -OutFile $uvZip -UseBasicParsing -TimeoutSec 120 } finally { $ProgressPreference = $prevProg }
            Expand-Archive -LiteralPath $uvZip -DestinationPath $uvDir -Force
            Remove-Item -LiteralPath $uvZip -Force -ErrorAction SilentlyContinue
            $uvCand = Get-ChildItem -LiteralPath $uvDir -Filter 'uv.exe' -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1
            if ($uvCand) {
                Add-UserPath $uvCand.DirectoryName
                Refresh-Path
            }
        } catch { Write-Aviso ("Download do uv falhou: " + $_.Exception.Message) }
    }
    if (Test-Cmd 'uv') { Write-Ok 'uv instalado'; return $true }
    Write-Aviso 'uv nao esta disponivel; modulos baseados em uv serao reportados na instalacao automatica.'
    return $false
}

function Ensure-ClaudeCli {
    if (Test-Cmd 'claude') {
        Write-Ok 'Claude Code CLI disponivel'
        return $true
    }
    Write-Info 'Claude Code CLI ausente. Instalando @anthropic-ai/claude-code via npm...'
    try {
        $npmCmd = Get-Command npm -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($npmCmd) {
            [void](Invoke-Native -FilePath $npmCmd.Source -Arguments @('install', '-g', '@anthropic-ai/claude-code') -Label 'Instalando Claude Code CLI')
            Add-UserPath (Join-Path $env:APPDATA 'npm')
            Refresh-Path
        }
    } catch { }
    if (Test-Cmd 'claude') { Write-Ok 'Claude Code CLI instalado'; return $true }
    Write-Aviso 'Claude Code CLI nao instalado automaticamente; modulos de plugin serao reportados na instalacao automatica.'
    return $false
}

function Invoke-PluginCli {
    param(
        [string]$PythonExe,
        [string]$SourceRoot,
        [string]$DataDirectory,
        [string[]]$CliArgs,
        [int]$TimeoutMs = 180000,
        [string]$Label = ''
    )
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $PythonExe
    $all = @('-m', 'antigravity_plugin') + $CliArgs
    $parts = @()
    foreach ($a in $all) {
        if ($a -match '\s') { $parts += ('"' + ($a -replace '"', '\"') + '"') } else { $parts += $a }
    }
    $psi.Arguments = ($parts -join ' ')
    $psi.WorkingDirectory = $SourceRoot
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.RedirectStandardInput = $true
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.EnvironmentVariables['PYTHONPATH'] = (Join-Path $SourceRoot 'src')
    $psi.EnvironmentVariables['ANTIGRAVITY_PLUGIN_DATA_DIR'] = $DataDirectory
    $psi.EnvironmentVariables['PYTHONIOENCODING'] = 'utf-8'
    $psi.EnvironmentVariables['PYTHONUNBUFFERED'] = '1'
    $p = New-Object System.Diagnostics.Process
    $p.StartInfo = $psi
    [void]$p.Start()
    # Fecha o stdin do filho: nenhum comando interativo (npm/npx/claude) pode ficar esperando o usuario.
    try { $p.StandardInput.Close() } catch { }
    # Le stdout e stderr em paralelo para nao travar quando um dos buffers enche.
    $outTask = $p.StandardOutput.ReadToEndAsync()
    $errTask = $p.StandardError.ReadToEndAsync()
    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    $frames = @('|', '/', '-', '\')
    $idx = 0
    $timedOut = $false
    $canRewrite = $true
    try { $null = [Console]::CursorLeft } catch { $canRewrite = $false }
    $hasSingleBar = $false
    try { $hasSingleBar = [bool]($script:ProgressActive -and (Get-Command Update-InstallProgress -ErrorAction SilentlyContinue)) } catch { $hasSingleBar = $false }
    if ($Label -and $hasSingleBar) {
        Update-InstallProgress -Detail ("{0}..." -f $Label) -Spinner $frames[0] -DetailColor 'DarkCyan'
    } elseif ($Label -and -not $canRewrite) {
        Write-Host ("  [..] {0}..." -f $Label) -ForegroundColor Gray
    }
    while (-not $p.WaitForExit(200)) {
        if ($sw.ElapsedMilliseconds -gt $TimeoutMs) { $timedOut = $true; break }
        if ($Label -and $hasSingleBar) {
            Update-InstallProgress -Detail ("{0}... ({1:0}s)" -f $Label, $sw.Elapsed.TotalSeconds) -Spinner $frames[$idx % 4] -DetailColor 'DarkCyan'
            $idx++
        } elseif ($Label -and $canRewrite) {
            $msg = ("`r  [{0}] {1}... ({2:0}s)   " -f $frames[$idx % 4], $Label, $sw.Elapsed.TotalSeconds)
            Write-Host -NoNewline $msg -ForegroundColor DarkCyan
            $idx++
        }
    }
    if ($timedOut) {
        try { & taskkill.exe /F /T /PID $p.Id 2>$null | Out-Null } catch { }
        try { if (-not $p.HasExited) { $p.Kill() } } catch { }
        try { [void]$p.WaitForExit(5000) } catch { }
    } else {
        try { $p.WaitForExit() } catch { }
    }
    $out = ''
    $err = ''
    try { if ($outTask.Wait(5000)) { $out = [string]$outTask.Result } } catch { }
    try { if ($errTask.Wait(5000)) { $err = [string]$errTask.Result } } catch { }
    if ($Label -and -not $hasSingleBar -and $canRewrite) { Write-Host -NoNewline ("`r" + (' ' * 90) + "`r") }
    $sw.Stop()
    $code = 1
    if ($timedOut) {
        $code = 124
        $limitText = [int]($TimeoutMs / 1000)
        $err = ($err.TrimEnd() + "`nTempo limite de ${limitText}s excedido em: $Label (processo encerrado)").Trim()
    } else {
        try { $code = [int]$p.ExitCode } catch { $code = 1 }
    }
    return @{ Code = $code; Out = $out; Err = $err; TimedOut = $timedOut }
}

function Stop-TrayProcesses {
    try {
        $procs = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -match 'antigravity_tray\.ps1' }
        foreach ($pr in $procs) { try { Stop-Process -Id $pr.ProcessId -Force -ErrorAction SilentlyContinue } catch { } }
    } catch { }
}

function Stop-AddonService([string]$NodeExe, [string]$AddonDir) {
    $svc = Join-Path $AddonDir 'scripts\desktop-service.mjs'
    if ((Test-Path -LiteralPath $svc) -and $NodeExe) {
        try { [void](Invoke-Native -FilePath $NodeExe -Arguments @($svc, 'stop')) } catch { }
    }
}

function Close-AntigravityIdeIfRunning {
    $procs = @(Get-Process -Name 'Antigravity IDE', 'Antigravity' -ErrorAction SilentlyContinue)
    if ($procs.Count -eq 0) { return $true }
    Write-Info 'Antigravity IDE está aberto; fechando automaticamente para aplicar o ajuste do proxy (será reaberto ao concluir)...'
    $seen = @{}
    foreach ($p in $procs) {
        $exePath = ''
        try { $exePath = [string]$p.Path } catch { }
        if (-not $exePath) {
            try { $exePath = [string]$p.MainModule.FileName } catch { }
        }
        $procName = [string]$p.ProcessName
        $key = if ($exePath) { $exePath.ToLowerInvariant() } else { 'name:' + $procName.ToLowerInvariant() }
        if (-not $seen.ContainsKey($key)) {
            $seen[$key] = $true
            try {
                [void](Save-ClosedAppRecord -StatePath $script:ReopenStatePath -Name $procName -Path $exePath)
            } catch { }
        }
    }
    foreach ($p in $procs) {
        try { [void]$p.CloseMainWindow() } catch { }
    }
    $deadline = (Get-Date).AddSeconds(8)
    while ((Get-Date) -lt $deadline) {
        $alive = @(Get-Process -Name 'Antigravity IDE', 'Antigravity' -ErrorAction SilentlyContinue)
        if ($alive.Count -eq 0) {
            Write-Ok 'Antigravity IDE fechado de forma segura'
            return $true
        }
        Start-Sleep -Milliseconds 300
    }
    foreach ($p in @(Get-Process -Name 'Antigravity IDE', 'Antigravity' -ErrorAction SilentlyContinue)) {
        try { Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue } catch { }
    }
    Start-Sleep -Milliseconds 400
    Write-Ok 'Antigravity IDE encerrado para aplicar o ajuste'
    return $true
}

function Wait-LocalApiReady {
    param([int]$WebPort = 50998, [int]$TimeoutSeconds = 10)
    $url = "http://127.0.0.1:$WebPort/api/status"
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        try {
            $r = Invoke-WebRequest -Uri $url -TimeoutSec 2 -UseBasicParsing -ErrorAction Stop
            if ($r.StatusCode -eq 200) {
                try {
                    $obj = $r.Content | ConvertFrom-Json
                    if ($obj -and ([string]$obj.product) -match '(?i)antigravity') { return $obj }
                } catch { }
            }
        } catch { }
        Start-Sleep -Milliseconds 350
    }
    return $null
}

function Get-IdeResources {
    $locals = @(
        (Join-Path $env:LOCALAPPDATA 'Programs\Antigravity IDE\resources'),
        (Join-Path $env:ProgramFiles 'Antigravity IDE\resources')
    )
    foreach ($r in $locals) { if (Test-Path -LiteralPath (Join-Path $r 'app')) { return $r } }
    return ''
}

function New-Shortcut([string]$LnkPath, [string]$Target, [string]$Arguments, [string]$WorkingDir, [string]$IconPath, [string]$Description) {
    $shell = New-Object -ComObject WScript.Shell
    $sc = $shell.CreateShortcut($LnkPath)
    $sc.TargetPath = $Target
    $sc.Arguments = $Arguments
    if ($WorkingDir) { $sc.WorkingDirectory = $WorkingDir }
    if ($IconPath) { $sc.IconLocation = $IconPath }
    if ($Description) { $sc.Description = $Description }
    $sc.Save()
}

function Test-AnyPath {
    param([string[]]$CandidatePaths, [string[]]$Commands = @())
    foreach ($p in $CandidatePaths) {
        if ([string]::IsNullOrWhiteSpace($p)) { continue }
        try {
            $exp = [Environment]::ExpandEnvironmentVariables($p)
            if (Test-Path -LiteralPath $exp) { return $true }
        } catch { }
    }
    foreach ($c in $Commands) {
        try { if (Get-Command $c -ErrorAction SilentlyContinue) { return $true } } catch { }
    }
    return $false
}

function Show-AgentsTable {
    param([hashtable[]]$Agents)
    $w1 = 22; $w2 = 16; $w3 = 26
    Write-Host ('  ┌' + ('─' * ($w1 + 2)) + '┬' + ('─' * ($w2 + 2)) + '┬' + ('─' * ($w3 + 2)) + '┐') -ForegroundColor DarkGray
    Write-Host ("  │ {0,-$w1} │ {1,-$w2} │ {2,-$w3} │" -f 'Agente / Editor', 'Situação', 'Ação') -ForegroundColor Cyan
    Write-Host ('  ├' + ('─' * ($w1 + 2)) + '┼' + ('─' * ($w2 + 2)) + '┼' + ('─' * ($w3 + 2)) + '┤') -ForegroundColor DarkGray
    foreach ($ag in $Agents) {
        $color = if ($ag.Detected) { 'Green' } else { 'DarkGray' }
        $st = if ($ag.Detected) { 'Detectado' } else { 'Não instalado' }
        Write-Host ("  │ {0,-$w1} │ {1,-$w2} │ {2,-$w3} │" -f $ag.Name, $st, $ag.Action) -ForegroundColor $color
    }
    Write-Host ('  └' + ('─' * ($w1 + 2)) + '┴' + ('─' * ($w2 + 2)) + '┴' + ('─' * ($w3 + 2)) + '┘') -ForegroundColor DarkGray
}

# ===========================================================================
# DESINSTALACAO
# ===========================================================================
if ($Uninstall) {
    Show-Banner -Subtitle 'Desinstalador do plugin (por usuário)' -Meta ([ordered]@{
        'Pasta' = $InstallDir
        'Dados' = $(if ($RemoveData) { "$DataDir (será removida)" } else { "$DataDir (preservada)" })
    })
    Write-Step -Number 1 -Total 4 -Title 'Encerrando processos e proxy local'
    Stop-TrayProcesses
    try { [void](Stop-PluginProcesses) } catch { Write-Aviso ("Não foi possível encerrar todo o plugin: " + $_.Exception.Message) }
    $node = (Get-Command node -ErrorAction SilentlyContinue | Select-Object -First 1)
    $nodeExe = if ($node) { $node.Source } else { '' }
    $addonDir = $AddonPath
    if (-not $addonDir) {
        if (Test-Path (Join-Path $InstallDir 'addon\scripts\desktop-service.mjs')) { $addonDir = Join-Path $InstallDir 'addon' }
        else { $addonDir = Join-Path $HOME 'antigravity-add-model' }
    }
    Stop-AddonService -NodeExe $nodeExe -AddonDir $addonDir
    Write-Ok 'Processos encerrados'

    Write-Step -Number 2 -Total 4 -Title 'Restaurando configuração do Antigravity IDE'
    if ($nodeExe) {
        $svc = Join-Path $addonDir 'scripts\ide.mjs'
        if (Test-Path -LiteralPath $svc) {
            try { [void](Invoke-Native -FilePath $nodeExe -Arguments @($svc, 'restore') -Label 'Restaurando ajuste do IDE') } catch { }
        }
    } else {
        Write-Info 'Node.js ausente; restauração do IDE pulada.'
    }

    Write-Step -Number 3 -Total 4 -Title 'Removendo atalhos e registros do Windows'
    try {
        $rk = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
        if (Get-ItemProperty -Path $rk -Name 'AntigravityPluginCanalqb' -ErrorAction SilentlyContinue) {
            Remove-ItemProperty -Path $rk -Name 'AntigravityPluginCanalqb' -ErrorAction SilentlyContinue
            Write-Ok 'Removida a entrada Iniciar com o Windows'
        }
    } catch { }
    try {
        $uk = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\$AppId"
        if (Test-Path $uk) { Remove-Item -Path $uk -Recurse -Force -ErrorAction SilentlyContinue; Write-Ok 'Removido registro em Aplicativos instalados' }
    } catch { }
    $paths = @(
        (Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Antigravity plugin canalqb.lnk'),
        (Join-Path $env:USERPROFILE 'Desktop\Antigravity plugin canalqb.lnk'),
        (Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Startup\Antigravity_Proxy.vbs')
    )
    foreach ($p in $paths) { if (Test-Path -LiteralPath $p) { Remove-Item -LiteralPath $p -Force -ErrorAction SilentlyContinue; Write-Ok "Removido: $p" } }

    Write-Step -Number 4 -Total 4 -Title 'Removendo arquivos instalados'
    if (Test-Path -LiteralPath $InstallDir) {
        try { Remove-Item -LiteralPath $InstallDir -Recurse -Force -ErrorAction Stop; Write-Ok "Removido: $InstallDir" }
        catch { Write-Aviso "Não foi possível remover tudo em $InstallDir (arquivo em uso?): $($_.Exception.Message)" }
    }
    if ($RemoveData) {
        if (Test-Path -LiteralPath $DataDir) {
            try { Remove-Item -LiteralPath $DataDir -Recurse -Force -ErrorAction Stop; Write-Ok "Dados removidos: $DataDir" }
            catch { Write-Aviso "Não foi possível remover dados em $DataDir" }
        }
    } else {
        Write-Info "Dados e credenciais preservados em $DataDir (use -RemoveData para apagar)."
    }
    Finish-InstallProgress -FinalMessage 'Desinstalação concluída!'
    Write-Host ''
    Write-Host ("  Desinstalação concluída em {0}." -f (Get-ElapsedText)) -ForegroundColor Green
    exit 0
}

# ===========================================================================
# INSTALACAO
# ===========================================================================
if (-not (Test-ValidPort -Candidate $Port)) {
    Fail "Porta inválida ($Port). Informe um inteiro entre 1024 e 65535 (exceto 11434 e 50998)."
}

$modeText = if ($Repair) { 'Reparo / Reinstalação' } elseif ($Silent) { 'Automática (-Silent)' } else { 'Automática (usuário local)' }
Show-Banner -Subtitle 'Instalador automático · Proxy, Gateway IA e Systray' -Meta ([ordered]@{
    'Modo'       = $modeText
    'Porta IDE'  = "http://127.0.0.1:$Port"
    'Instalação' = $InstallDir
    'Dados'      = $DataDir
})
Write-Log "Inicio da instalacao v$Version (Port=$Port Silent=$Silent Repair=$Repair)"
Init-InstallProgress

if (-not (Test-Path -LiteralPath (Join-Path $RepoRoot 'src\antigravity_plugin\__main__.py'))) {
    Fail "Arquivos do plugin não encontrados em $RepoRoot. Execute este instalador a partir da pasta do projeto (install\INSTALADOR.ps1)."
}

# --- 1/10 Pre-requisitos ---------------------------------------------------
Write-Step -Number 1 -Total $script:TotalSteps -Title 'Verificando pré-requisitos (Node.js, Git, Python, IDE)'

Add-UserPath 'C:\Program Files\nodejs'
$nodeCmd = Get-Command node -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $nodeCmd) {
    [void](Invoke-Winget -Id 'OpenJS.NodeJS.LTS' -Friendly 'Node.js LTS')
    Add-UserPath 'C:\Program Files\nodejs'
    Refresh-Path
}
if (-not (Test-Cmd 'node')) { Fail 'Node.js 22.13+ é necessário para o proxy local. Instale em https://nodejs.org e execute novamente.' }
$nodeExe = (Get-Command node).Source
$nv = (& node -v).Trim()
$nvOk = $false
try { if ([version]($nv.TrimStart('v')) -ge [version]'22.13.0') { $nvOk = $true } } catch { }
if (-not $nvOk) {
    Write-Aviso "Node.js $nv é inferior a 22.13. Tentando atualizar via winget..."
    if (Invoke-Winget -Id 'OpenJS.NodeJS.LTS' -Friendly 'Node.js LTS') {
        $nv = (& node -v).Trim()
        try { if ([version]($nv.TrimStart('v')) -ge [version]'22.13.0') { $nvOk = $true } } catch { }
    }
}
if (-not $nvOk) { Fail "Node.js $nv é menor que 22.13. Atualize em https://nodejs.org e execute novamente." }
Write-Ok "Node.js $nv"

Add-UserPath 'C:\Program Files\Git\cmd'
if (-not (Test-Cmd 'git')) {
    [void](Invoke-Winget -Id 'Git.Git' -Friendly 'Git')
    Add-UserPath 'C:\Program Files\Git\cmd'
    Refresh-Path
}
if (-not (Test-Cmd 'git')) { Fail 'Git é necessário para preparar o complemento. Instale em https://git-scm.com/download/win.' }
Write-Ok ("Git " + ((& git --version).Trim() -replace '^git version\s+', ''))

$py = Get-PythonExe
if (-not $py) {
    Write-Aviso 'Python 3.10+ não encontrado. Tentando instalar Python 3.12 via winget...'
    [void](Invoke-Winget -Id 'Python.Python.3.12' -Friendly 'Python 3.12')
    $py = Get-PythonExe
}
if (-not $py) { Fail 'Python 3.10+ é necessário. Instale em https://www.python.org/downloads/ (marque Add python.exe to PATH) e execute novamente.' }
Write-Ok "$($py.Version) ($($py.Path))"
$pythonExe = $py.Path

$ideResources = Get-IdeResources
if ($ideResources) { Write-Ok "Antigravity IDE localizado" }
else { Write-Aviso 'Antigravity IDE não encontrado nos caminhos padrão (o ajuste do IDE será pulado). Instale em https://antigravity.google/download' }

[void](Ensure-Uv)
[void](Ensure-ClaudeCli)

# --- 2/10 Complemento antigravity-add-model --------------------------------
Write-Step -Number 2 -Total $script:TotalSteps -Title 'Preparando complemento local do proxy (antigravity-add-model)'
if (-not $AddonPath) {
    $cands = @(
        (Join-Path $InstallDir 'addon'),
        (Join-Path $HOME 'antigravity-add-model')
    )
    foreach ($c in $cands) { if (Test-Path (Join-Path $c 'scripts\desktop-service.mjs')) { $AddonPath = $c; break } }
    if (-not $AddonPath) { $AddonPath = Join-Path $InstallDir 'addon' }
}
$addonNeedsBuild = -not (Test-Path -LiteralPath (Join-Path $AddonPath 'dist\standaloneService.js'))
if (-not (Test-Path -LiteralPath (Join-Path $AddonPath 'scripts\desktop-service.mjs'))) {
    if (Test-Path -LiteralPath $AddonPath) {
        Write-Info "Limpando pasta incompleta do complemento..."
        try { Remove-Item -LiteralPath $AddonPath -Recurse -Force -ErrorAction SilentlyContinue } catch { }
    }
    $pai = Split-Path -Parent $AddonPath
    if ($pai -and -not (Test-Path $pai)) { New-Item -ItemType Directory -Path $pai -Force | Out-Null }
    $cloneCode = Invoke-Native -FilePath 'git' -Arguments @('clone', '--depth', '1', 'https://github.com/vahapogut/antigravity-add-model.git', $AddonPath) -Label 'Baixando complemento do proxy'
    if ($cloneCode -ne 0) { Fail 'Download do complemento falhou. Verifique sua conexão e tente novamente.' }
    $addonNeedsBuild = $true
}
if ($Repair -or $addonNeedsBuild -or -not (Test-Path (Join-Path $AddonPath 'node_modules'))) {
    $npmCode = Invoke-Native -FilePath 'npm' -Arguments @('ci', '--ignore-scripts', '--no-audit', '--no-fund') -WorkDir $AddonPath -Label 'Instalando dependências do complemento'
    if ($npmCode -ne 0) { Fail 'npm ci do complemento falhou.' }
    $buildCode = Invoke-Native -FilePath 'npm' -Arguments @('run', 'build') -WorkDir $AddonPath -Label 'Compilando complemento do proxy'
    if ($buildCode -ne 0) { Fail 'npm run build do complemento falhou.' }
}
if (-not (Test-Path (Join-Path $AddonPath 'dist\standaloneService.js'))) { Fail 'Compilação do complemento ausente.' }
Write-Ok "Complemento pronto em $AddonPath"

# --- 3/10 Parar instancias existentes --------------------------------------
Write-Step -Number 3 -Total $script:TotalSteps -Title 'Encerrando instâncias anteriores do plugin'
Stop-TrayProcesses
try {
    [void](Stop-PluginProcesses)
} catch {
    Fail ("Não foi possível encerrar o servidor do plugin antes de copiar os arquivos: " + $_.Exception.Message)
}
Stop-AddonService -NodeExe $nodeExe -AddonDir $AddonPath
$oldVbs = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Startup\Antigravity_Proxy.vbs'
if (Test-Path -LiteralPath $oldVbs) {
    Remove-Item -LiteralPath $oldVbs -Force -ErrorAction SilentlyContinue
    Write-Ok 'Removido script antigo de inicialização (porta fixa)'
}
if (Test-PortInUse -PortNum $Port) {
    Write-Aviso "A porta $Port ainda parece ocupada por outro processo; o serviço tentará assumir ou avisará na validação."
}
Write-Ok 'Instâncias anteriores encerradas'

# --- 4/10 Ajuste do Antigravity IDE ----------------------------------------
Write-Step -Number 4 -Total $script:TotalSteps -Title 'Aplicando ajuste do Antigravity IDE'
if ($ideResources) {
    [void](Close-AntigravityIdeIfRunning)
    $checkCode = Invoke-Native -FilePath $nodeExe -Arguments @('scripts\ide.mjs', 'check') -WorkDir $AddonPath -Label 'Verificando compatibilidade do Antigravity IDE'
    if ($checkCode -ne 0) { Fail 'ide.mjs check recusou a versão instalada do Antigravity IDE.' }
    $applyCode = Invoke-Native -FilePath $nodeExe -Arguments @('scripts\ide.mjs', 'apply', '--port', [string]$Port) -WorkDir $AddonPath -Label ("Configurando IDE para porta $Port")
    if ($applyCode -ne 0) { Fail 'ide.mjs apply falhou. Feche o Antigravity IDE e execute o instalador novamente.' }
    Write-Ok "Antigravity IDE apontando para http://127.0.0.1:$Port"
} else {
    Write-Aviso 'Antigravity IDE ausente: ajuste do IDE pulado.'
}

# --- 5/10 Copiar arquivos do plugin ----------------------------------------
Write-Step -Number 5 -Total $script:TotalSteps -Title 'Sincronizando arquivos do plugin'
try {
    Sync-PluginDirectories -RepoRoot $RepoRoot -InstallDir $InstallDir
} catch {
    Fail ("Falha ao copiar o plugin para $InstallDir : " + $_.Exception.Message)
}
$installedMain = Join-Path $InstallDir 'src\antigravity_plugin\__main__.py'
if (-not (Test-Path -LiteralPath $installedMain)) {
    Fail "Instalação incompleta: arquivo ausente em $installedMain"
}
Write-Ok "Plugin sincronizado de forma atômica em $InstallDir"

# --- 6/10 Inicializar configuracao e banco local ---------------------------
Write-Step -Number 6 -Total $script:TotalSteps -Title 'Inicializando banco local, migração e catálogo'
$initArgs = @('init', '--port', [string]$Port, '--addon-path', $AddonPath, '--addon-data-dir', $AddonDataDir, '--json')
$res = Invoke-PluginCli -PythonExe $pythonExe -SourceRoot $InstallDir -DataDirectory $DataDir -CliArgs $initArgs
if ($res.Code -ne 0) {
    Write-Log ($res.Out + "`n" + $res.Err)
    if ($res.Err) { Write-Host $res.Err -ForegroundColor Red }
    Fail 'Falha ao inicializar o plugin (init).'
}
try {
    $j = $res.Out | ConvertFrom-Json
    Write-Ok ("Configuração inicializada na porta $($j.port) (dados e credenciais preservados)")
} catch { Write-Ok 'Plugin inicializado.' }
try { [void](Invoke-PluginCli -PythonExe $pythonExe -SourceRoot $InstallDir -DataDirectory $DataDir -CliArgs @('update', '--mark-current', '--json')) } catch { }

# --- 7/10 Atalhos, autoinicio e Aplicativos instalados ---------------------
Write-Step -Number 7 -Total $script:TotalSteps -Title 'Registrando autoinício, atalhos e desinstalador'
$res = Invoke-PluginCli -PythonExe $pythonExe -SourceRoot $InstallDir -DataDirectory $DataDir -CliArgs @('startup', 'on', '--json')
if ($res.Code -eq 0) { Write-Ok 'Iniciar com o Windows ativado (HKCU Run)' } else { Write-Aviso 'Não foi possível registrar Iniciar com o Windows.' }

$trayScript = Join-Path $InstallDir 'tray\antigravity_tray.ps1'
$iconPath = Join-Path $InstallDir 'assets\tray.ico'
$startMenuLnk = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Antigravity plugin canalqb.lnk'
try {
    New-Shortcut -LnkPath $startMenuLnk -Target 'powershell.exe' -Arguments ('-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "' + $trayScript + '"') -WorkingDir $InstallDir -IconPath $iconPath -Description "$ProductName v$Version"
    Write-Ok 'Atalho no Menu Iniciar criado'
} catch { Write-Aviso "Falha ao criar atalho no Menu Iniciar: $($_.Exception.Message)" }
if ($DesktopShortcut) {
    $deskLnk = Join-Path $env:USERPROFILE 'Desktop\Antigravity plugin canalqb.lnk'
    try {
        New-Shortcut -LnkPath $deskLnk -Target 'powershell.exe' -Arguments ('-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "' + $trayScript + '"') -WorkingDir $InstallDir -IconPath $iconPath -Description "$ProductName v$Version"
        Write-Ok 'Atalho na Área de Trabalho criado'
    } catch { Write-Aviso "Falha ao criar atalho na Área de Trabalho: $($_.Exception.Message)" }
}

$uninstallScript = Join-Path $InstallDir 'install\INSTALADOR.ps1'
$uninstKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\$AppId"
try {
    if (-not (Test-Path $uninstKey)) { New-Item -Path $uninstKey -Force | Out-Null }
    $uninstCmd = 'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "' + $uninstallScript + '" -Uninstall'
    $quietCmd = $uninstCmd + ' -Silent'
    Set-ItemProperty -Path $uninstKey -Name 'DisplayName' -Value $ProductName
    Set-ItemProperty -Path $uninstKey -Name 'DisplayVersion' -Value $Version
    Set-ItemProperty -Path $uninstKey -Name 'Publisher' -Value $Publisher
    Set-ItemProperty -Path $uninstKey -Name 'DisplayIcon' -Value $iconPath
    Set-ItemProperty -Path $uninstKey -Name 'InstallLocation' -Value $InstallDir
    Set-ItemProperty -Path $uninstKey -Name 'UninstallString' -Value $uninstCmd
    Set-ItemProperty -Path $uninstKey -Name 'QuietUninstallString' -Value $quietCmd
    Set-ItemProperty -Path $uninstKey -Name 'URLInfoAbout' -Value 'https://canalqb.com.br'
    Set-ItemProperty -Path $uninstKey -Name 'NoModify' -Value 1
    Set-ItemProperty -Path $uninstKey -Name 'NoRepair' -Value 1
    Write-Ok 'Registrado em "Aplicativos instalados" do Windows'
} catch { Write-Aviso "Falha ao registrar desinstalador: $($_.Exception.Message)" }

# --- 8/10 Deteccao e integracao automatica de agentes ----------------------
Write-Step -Number 8 -Total $script:TotalSteps -Title 'Detectando agentes de IA instalados'
$claudePresent = Test-AnyPath -CandidatePaths @(
    (Join-Path $HOME '.claude\settings.json'),
    (Join-Path $env:APPDATA 'Claude\claude_desktop_config.json')
) -Commands @('claude')
$opencodePresent = Test-AnyPath -CandidatePaths @(
    (Join-Path $HOME '.config\opencode\opencode.jsonc'),
    (Join-Path $HOME '.config\opencode\opencode.json'),
    (Join-Path $env:APPDATA 'opencode\opencode.jsonc')
) -Commands @('opencode')
$workbuddyPresent = Test-AnyPath -CandidatePaths @(
    (Join-Path $HOME '.workbuddy-ai\models.json'),
    (Join-Path $env:APPDATA 'WorkBuddyAI'),
    (Join-Path $env:LOCALAPPDATA 'WorkBuddyAI')
) -Commands @('WorkBuddyAI')
$kimiPresent = Test-AnyPath -CandidatePaths @(
    (Join-Path $HOME '.kimi-code\config.toml'),
    (Join-Path $env:APPDATA 'Kimi'),
    (Join-Path $env:LOCALAPPDATA 'Kimi')
) -Commands @('kimi')

$agentRows = @(
    @{ Name = 'Antigravity IDE'; Detected = [bool]$ideResources; Action = $(if ($ideResources) { 'Proxy local (padrão)' } else { 'Opcional' }) },
    @{ Name = 'Claude CLI/Desktop'; Detected = $claudePresent; Action = $(if ($claudePresent) { 'Gateway + MCP local' } else { '—' }) },
    @{ Name = 'OpenCode'; Detected = $opencodePresent; Action = $(if ($opencodePresent) { 'opencode.jsonc + gateway' } else { '—' }) },
    @{ Name = 'WorkBuddy AI'; Detected = $workbuddyPresent; Action = $(if ($workbuddyPresent) { 'Sync pela aba Agentes' } else { '—' }) },
    @{ Name = 'Kimi Code'; Detected = $kimiPresent; Action = $(if ($kimiPresent) { 'Sync pela aba Agentes' } else { '—' }) }
)
if (-not $script:ProgressActive) { Show-AgentsTable -Agents $agentRows }

$useClaude = $claudePresent
$useOpencode = $opencodePresent
if ($claudePresent -or $opencodePresent) {
    Write-Info 'Integrando automaticamente os agentes detectados ao gateway local...'
}
Write-Log ("Agentes detectados: Claude=$claudePresent OpenCode=$opencodePresent WorkBuddy=$workbuddyPresent Kimi=$kimiPresent; integrados: Claude=$useClaude OpenCode=$useOpencode")
$sel = @('Antigravity IDE')
if ($useClaude) { $sel += 'Claude' }
if ($useOpencode) { $sel += 'OpenCode' }
$script:InstallAgentsSummary = ($sel -join ', ')
Write-Ok ('Integrações ativas: ' + $script:InstallAgentsSummary)

# --- 8.1/10 Instalar modulos ativados e conectar MCP/skills ----------------
if (-not $NoLaunch -and -not $SkipModules) {
    Update-InstallProgress -Percent 76 -Detail 'Instalando módulos IA ativados e conectando MCP + skills aos agentes...'
    $res = Invoke-PluginCli -PythonExe $pythonExe -SourceRoot $InstallDir -DataDirectory $DataDir -CliArgs @('install-modules', '--json') -TimeoutMs 1800000 -Label 'Instalando módulos ativados e conectando MCP + skills'
    $instSummary = $null
    try { $instSummary = $res.Out | ConvertFrom-Json } catch { }
    if ($res.TimedOut) {
        Write-Aviso 'A instalação dos módulos excedeu o tempo limite de 30 minutos e foi interrompida; o instalador continuará sem travar.'
        Write-Aviso 'Use o botão "Instalar" na aba Módulos IA da interface para concluir os módulos pendentes.'
    }
    if ($instSummary -and $null -ne $instSummary.installed_count) {
        $script:InstallModulesSummary = ("{0} instalados · {1} falha(s)" -f $instSummary.installed_count, $instSummary.failed_count)
        Write-Ok ("Módulos instalados: {0} · falhas: {1} · ignorados: {2}" -f $instSummary.installed_count, $instSummary.failed_count, $instSummary.skipped_count)
        foreach ($m in @($instSummary.modules)) {
            if ($m.ok) { Write-Log ("[ok] [{0}] {1} — {2}" -f $m.status, $m.id, $m.detail) }
            else { Write-Aviso ("[{0}] {1} — {2}" -f $m.status, $m.id, $m.detail) }
        }
    } elseif ($res.Code -eq 0) {
        Write-Ok 'Módulos ativados processados; configurações de MCP e skills dos agentes conectadas'
    } elseif (-not $res.TimedOut) {
        Write-Aviso 'Instalação automática de alguns módulos não concluída; use o botão "Token" e "Instalar" na aba Módulos IA da interface.'
    }
    if ($res.Code -ne 0 -and $res.Err) {
        Write-Log ($res.Out + "`n" + $res.Err)
        if (-not $script:ProgressActive) {
            $tail = @(($res.Err -split "`r?`n") | Where-Object { $_ -and $_.Trim() -ne '' } | Select-Object -Last 8)
            foreach ($tl in $tail) { Write-Host ('    ' + $tl.Trim()) -ForegroundColor DarkYellow }
        }
    }
    Update-InstallProgress -Percent 82 -Detail 'Testando cada módulo IA ativado (saúde, executável e MCP)...'
    $resT = Invoke-PluginCli -PythonExe $pythonExe -SourceRoot $InstallDir -DataDirectory $DataDir -CliArgs @('test-modules', '--json') -TimeoutMs 600000 -Label 'Testando módulos ativados'
    $testSummary = $null
    try { $testSummary = $resT.Out | ConvertFrom-Json } catch { }
    if ($testSummary) {
        if ($testSummary.ok) {
            $script:InstallModulesSummary = ("{0}/{0} ativos e testados" -f $testSummary.total)
            Write-Ok ("Todos os {0} módulos ativados passaram no teste" -f $testSummary.total)
        } else {
            $script:InstallModulesSummary = ("{0} ok · {1} falha(s)" -f $testSummary.passed, $testSummary.failed)
            Write-Aviso ("Teste dos módulos: {0} ok · {1} falha(s)" -f $testSummary.passed, $testSummary.failed)
            foreach ($t in @($testSummary.items)) {
                if (-not $t.ok) { Write-Aviso ("[{0}] {1} — {2}" -f $t.id, $t.detail, (@($t.tools) -join ', ')) }
            }
        }
    } elseif ($resT.Code -eq 0) {
        Write-Ok 'Módulos ativados testados'
    } elseif ($resT.TimedOut) {
        Write-Aviso 'O teste dos módulos excedeu o tempo limite; o instalador continuará. Veja a aba Módulos IA depois.'
    } else {
        Write-Aviso 'Não foi possível testar todos os módulos agora; veja a aba Módulos IA.'
    }
}

# --- 9/10 Iniciar servicos e aplicar integracoes ---------------------------
Write-Step -Number 9 -Total $script:TotalSteps -Title 'Iniciando proxy, API local, integrações e systray'
if ($NoLaunch) {
    Write-Aviso '-NoLaunch usado: serviços e systray não foram iniciados.'
} else {
    $res = Invoke-PluginCli -PythonExe $pythonExe -SourceRoot $InstallDir -DataDirectory $DataDir -CliArgs @('service', 'start', '--json')
    if ($res.Code -eq 0) { Write-Ok "Proxy local iniciado na porta $Port" } else { Write-Aviso 'Proxy não iniciou de imediato; a systray tentará novamente.' }

    $res = Invoke-PluginCli -PythonExe $pythonExe -SourceRoot $InstallDir -DataDirectory $DataDir -CliArgs @('ensure-server')
    if ($res.Code -eq 0) {
        if ($res.Out -match '127\.0\.0\.1:(\d+)') { $script:DetectedWebPort = [int]$Matches[1] }
        Write-Ok 'Servidor da API local iniciado'
    } else { Write-Aviso 'Servidor local levou mais tempo para subir; validando na próxima etapa.' }

    if ($useClaude) {
        $res = Invoke-PluginCli -PythonExe $pythonExe -SourceRoot $InstallDir -DataDirectory $DataDir -CliArgs @('integrate-claude', '--json')
        if ($res.Code -eq 0) { Write-Ok 'Claude (CLI e Desktop) integrado ao gateway local' } else { Write-Aviso 'Integração do Claude não concluída; tente depois pela interface.' }
    }
    if ($useOpencode) {
        $res = Invoke-PluginCli -PythonExe $pythonExe -SourceRoot $InstallDir -DataDirectory $DataDir -CliArgs @('sync-opencode', '--json')
        if ($res.Code -eq 0) { Write-Ok 'OpenCode (opencode.jsonc) validado e integrado ao gateway local' } else { Write-Aviso 'OpenCode não sincronizado agora; revise na aba Modelos no Antigravity.' }
    }
    try {
        $vbs = Join-Path $InstallDir 'tray\launch_tray.vbs'
        Start-Process -FilePath 'wscript.exe' -ArgumentList ('"' + $vbs + '"')
        Write-Ok 'Ícone da systray iniciado'
    } catch { Write-Aviso "Falha ao iniciar o systray: $($_.Exception.Message)" }
}

# --- 10/10 Validacao final ao vivo -----------------------------------------
Write-Step -Number 10 -Total $script:TotalSteps -Title 'Validação final ao vivo'
$webPort = if ($script:DetectedWebPort) { [int]$script:DetectedWebPort } else { 50998 }
$liveStatus = $null
if (-not $NoLaunch) {
    $liveStatus = Wait-LocalApiReady -WebPort $webPort -TimeoutSeconds 10
}
if (-not $liveStatus) {
    $res = Invoke-PluginCli -PythonExe $pythonExe -SourceRoot $InstallDir -DataDirectory $DataDir -CliArgs @('status', '--json')
    if ($res.Out) { try { $liveStatus = $res.Out | ConvertFrom-Json } catch { } }
    if ($liveStatus -and $liveStatus.web_port -and [int]$liveStatus.web_port -ne $webPort) {
        $webPort = [int]$liveStatus.web_port
        if (-not $NoLaunch) {
            $retryLive = Wait-LocalApiReady -WebPort $webPort -TimeoutSeconds 6
            if ($retryLive) { $liveStatus = $retryLive }
        }
    }
}
if ($liveStatus -and $liveStatus.web_port) { $webPort = [int]$liveStatus.web_port }

Finish-InstallProgress -FinalMessage ("$ProductName v$Version instalado e validado!")

$w = 66
$border = '─' * $w
Write-Host ('┌' + $border + '┐') -ForegroundColor Green
$okHead = ("  $ProductName v$Version instalado com sucesso!  (" + (Get-ElapsedText) + ")")
if ($okHead.Length -gt $w) { $okHead = $okHead.Substring(0, $w) }
Write-Host ('│' + $okHead.PadRight($w) + '│') -ForegroundColor Green
Write-Host ('├' + $border + '┤') -ForegroundColor Green
$summaryRows = @(
    @('Interface', $SiteUrl),
    @('API / UI', "http://127.0.0.1:$webPort/"),
    @('Gateway IA', "http://127.0.0.1:$webPort/v1  (OpenAI / Anthropic)"),
    @('Proxy IDE', "http://127.0.0.1:$Port"),
    @('Instalação', $InstallDir),
    @('Dados/Logs', $DataDir)
)
if ($script:InstallAgentsSummary) {
    $summaryRows = @(@('Agentes', $script:InstallAgentsSummary)) + $summaryRows
}
if ($script:InstallModulesSummary) {
    $summaryRows = @(@('Módulos IA', $script:InstallModulesSummary)) + $summaryRows
}
if ($liveStatus -and $liveStatus.counts) {
    $svcSt = if ($liveStatus.service -and $liveStatus.service.status) { [string]$liveStatus.service.status } else { 'verificando' }
    $summaryRows = @(
        @('Status', ("Serviço: {0} · API local: OK (porta {1})" -f $svcSt, $webPort)),
        @('Catálogo', ("{0} fornecedores · {1} tokens · {2} modelos ativos" -f $liveStatus.counts.providers, $liveStatus.counts.credentials, $liveStatus.counts.models_active))
    ) + $summaryRows
}
foreach ($row in $summaryRows) {
    $line = ('  {0,-12}: {1}' -f $row[0], $row[1])
    if ($line.Length -gt $w) { $line = $line.Substring(0, $w - 3) + '...' }
    Write-Host ('│' + $line.PadRight($w) + '│') -ForegroundColor White
}
Write-Host ('└' + $border + '┘') -ForegroundColor Green
if ($script:InstallWarnings.Count -gt 0) {
    Write-Host ''
    Write-Host '  Avisos registrados durante a instalação:' -ForegroundColor Yellow
    foreach ($wn in ($script:InstallWarnings | Select-Object -Unique | Select-Object -First 6)) {
        Write-Host ("  [!!] {0}" -f $wn) -ForegroundColor Yellow
    }
}
Write-Host ''
Write-Host '  • O ícone "Antigravity plugin canalqb" está na bandeja (ao lado do relógio).' -ForegroundColor Cyan
Write-Host '  • Clique esquerdo abre o painel; clique direito abre o menu rápido.' -ForegroundColor Cyan
Write-Host '  • Para desinstalar: Configurações do Windows > Aplicativos instalados.' -ForegroundColor DarkGray
Write-Host ''

try {
    $reopened = @(Restore-ClosedApps -StatePath $script:ReopenStatePath)
    if ($reopened.Count -gt 0) {
        Write-Ok ('Aplicativo(s) reaberto(s) automaticamente: ' + ($reopened -join ', '))
    }
} catch { }
if (-not $Silent -and -not $NoLaunch -and -not $NoBrowser) {
    try { Start-Process $SiteUrl } catch { }
}
exit 0
