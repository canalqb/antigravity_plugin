#Requires -Version 5.1
<#
.SYNOPSIS
    Instalador do "Antigravity plugin canalqb" (systray + gerenciador de provedores/modelos/tokens
    + proxy local do Antigravity IDE em http://127.0.0.1:50999).

.DESCRIPTION
    Instalacao por usuario (sem administrador). Valida/instala pre-requisitos pelo winget quando
    disponivel (Node.js 22.13+, Git, Python 3.10+), clona/compila o complemento antigravity-add-model
    quando necessario, aplica o ajuste do Antigravity IDE, copia o plugin para
    %LOCALAPPDATA%\Programs\antigravity-plugin-canalqb, cria o icone da systray com o icone
    assets\tray.ico, registra atalhos, "Aplicativos instalados" (desinstalador) e "Iniciar com o
    Windows" (HKCU\...\Run). Nao exige administrador.

.PARAMETER Port
    Porta de acesso (padrao 50999). Tambem aceita /PORT=NNNNN na linha de comando.

.PARAMETER Silent
    Instalacao silenciosa (sem interacao; tambem aceita /SILENT).

.PARAMETER DesktopShortcut
    Cria atalho na Area de Trabalho (alem do Menu Iniciar).

.PARAMETER NoDeps
    Nao tenta instalar pre-requisitos ausentes via winget (apenas valida e orienta).

.PARAMETER NoLaunch
    Nao inicia o systray/servico ao final.

.PARAMETER Uninstall
    Desinstala o plugin (mantem dados do usuario por padrao).

.PARAMETER RemoveData
    Com -Uninstall: remove tambem %LOCALAPPDATA%\antigravity-plugin-canalqb.

.PARAMETER Repair
    Reinstala os arquivos sobre a instalacao existente, preservando dados/credenciais.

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
    [switch]$Uninstall,
    [switch]$RemoveData,
    [switch]$Repair
)

$ErrorActionPreference = 'Stop'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }

# aceita /SILENT e /PORT=NNNNN
foreach ($a in $args) {
    if ($a -match '^/SILENT$' -or $a -match '^-Silent$') { $Silent = $true }
    if ($a -match '^/PORT=(\d+)$') { $Port = [int]$Matches[1] }
}

$ProductName = 'Antigravity plugin canalqb'
$AppId = 'antigravity-plugin-canalqb'
$Publisher = 'CanalQb'
$RepoRoot = Split-Path -Parent $PSScriptRoot
$VersionFile = Join-Path $RepoRoot 'VERSION'
$Version = '1.0.0'
if (Test-Path -LiteralPath $VersionFile) { $Version = (Get-Content -LiteralPath $VersionFile -Raw).Trim() }

# --- Bootstrap: permite executar este PS1 baixado sozinho (ex.: link direto da pagina web) ---
if (-not (Test-Path -LiteralPath (Join-Path $RepoRoot 'src\antigravity_plugin\__main__.py'))) {
    if ($Uninstall) {
        Write-Host '[ERRO] Instalador completo nao encontrado. Use o atalho instalado em Aplicativos instalados.' -ForegroundColor Red
        exit 1
    }
    Write-Host ''
    Write-Host '== Bootstrap: baixando o repositorio Antigravity plugin canalqb do GitHub...' -ForegroundColor Cyan
    $zipUrl = 'https://github.com/canalqb/antigravity_plugin/archive/refs/heads/main.zip'
    $tmpRoot = Join-Path $env:TEMP ('antigravity-plugin-bootstrap-' + [Guid]::NewGuid().ToString('N').Substring(0, 8))
    try {
        New-Item -ItemType Directory -Path $tmpRoot -Force | Out-Null
        $zip = Join-Path $tmpRoot 'repo.zip'
        try { [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 } catch { }
        Invoke-WebRequest -Uri $zipUrl -OutFile $zip -UseBasicParsing
        Expand-Archive -LiteralPath $zip -DestinationPath $tmpRoot -Force
        $extracted = Get-ChildItem -Path $tmpRoot -Directory | Where-Object { Test-Path (Join-Path $_.FullName 'install\INSTALADOR.ps1') } | Select-Object -First 1
        if (-not $extracted) { throw 'Estrutura do repositorio nao reconhecida' }
        $reArgs = @()
        foreach ($kv in $PSBoundParameters.GetEnumerator()) {
            if ($kv.Value -is [switch]) { if ($kv.Value.IsPresent) { $reArgs += ('-' + $kv.Key) } }
            else { $reArgs += ('-' + $kv.Key); $reArgs += [string]$kv.Value }
        }
        foreach ($a in $args) { $reArgs += [string]$a }
        Write-Host '  Repositorio baixado. Executando o instalador...' -ForegroundColor Green
        & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $extracted.FullName 'install\INSTALADOR.ps1') @reArgs
        exit $LASTEXITCODE
    } catch {
        Write-Host "[ERRO] Falha no bootstrap: $($_.Exception.Message)" -ForegroundColor Red
        Write-Host "Baixe manualmente $zipUrl e execute install\INSTALADOR.ps1." -ForegroundColor Yellow
        exit 1
    }
}
$LogsDir = Join-Path $DataDir 'logs'
if (-not (Test-Path -LiteralPath $LogsDir)) { New-Item -ItemType Directory -Path $LogsDir -Force | Out-Null }
$InstallLog = Join-Path $LogsDir 'install.log'

function Write-Log([string]$Msg) {
    try { Add-Content -LiteralPath $InstallLog -Value ((Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + ' | ' + $Msg) -Encoding UTF8 } catch { }
}
function Write-Step([string]$Msg) { Write-Host ''; Write-Host "== $Msg" -ForegroundColor Cyan; Write-Log $Msg }
function Write-Ok([string]$Msg) { Write-Host "  [ok] $Msg" -ForegroundColor Green; Write-Log "[ok] $Msg" }
function Write-Info([string]$Msg) { Write-Host "  [info] $Msg" -ForegroundColor Gray; Write-Log "[info] $Msg" }
function Write-Aviso([string]$Msg) { Write-Host "  [aviso] $Msg" -ForegroundColor Yellow; Write-Log "[aviso] $Msg" }
function Fail([string]$Msg) { Write-Host "  [ERRO] $Msg" -ForegroundColor Red; Write-Log "[ERRO] $Msg"; exit 1 }

# Executa comando nativo (git/npm/node/winget) sem que o stderr vire erro terminante no PowerShell 5.1
# quando $ErrorActionPreference='Stop'. Retorna o exit code.
function Invoke-Native {
    param(
        [Parameter(Mandatory = $true)][string]$FilePath,
        [string[]]$Arguments = @(),
        [string]$WorkDir = ''
    )
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    $pushed = $false
    try {
        if ($WorkDir) { Push-Location -LiteralPath $WorkDir; $pushed = $true }
        & $FilePath @Arguments 2>&1 | ForEach-Object { Write-Host $_ }
        $code = $LASTEXITCODE
        if ($null -eq $code) { $code = 0 }
        return [int]$code
    } finally {
        if ($pushed) { Pop-Location }
        $ErrorActionPreference = $prevEap
    }
}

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
        Write-Ok "PATH do usuario atualizado: + $Dir"
    }
    if (-not (($env:Path -split ';') -contains $Dir)) { $env:Path = $env:Path.TrimEnd(';') + ';' + $Dir }
}

function Invoke-Winget([string]$Id, [string]$Friendly) {
    if ($NoDeps) { Write-Aviso "$Friendly ausente e -NoDeps foi usado."; return $false }
    if (-not (Test-Cmd 'winget')) { Write-Aviso "$Friendly ausente e winget nao esta disponivel. Instale manualmente."; return $false }
    Write-Info "Instalando $Friendly via winget ($Id)..."
    [void](Invoke-Native -FilePath 'winget' -Arguments @('install', '--id', $Id, '-e', '--accept-package-agreements', '--accept-source-agreements', '--silent'))
    Refresh-Path
    return $true
}

function Get-PythonExe {
    $cmd = Get-Command python -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($cmd -and $cmd.Source) {
        try {
            $v = & $cmd.Source --version 2>&1 | Out-String
            if ($v -match 'Python\s+3\.(\d+)') { return @{ Path = $cmd.Source; Version = $v.Trim() } }
        } catch { }
    }
    $cands = @(
        (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe'),
        (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python311\python.exe'),
        (Join-Path $env:LOCALAPPDATA 'Python\bin\python.exe'),
        (Join-Path $env:LOCALAPPDATA 'Python\pythoncore-3.11-64\python.exe'),
        (Join-Path $env:LOCALAPPDATA 'Python\pythoncore-3.15-64\python.exe'),
        'C:\Program Files\Python312\python.exe',
        'C:\Program Files\Python311\python.exe'
    )
    foreach ($c in $cands) {
        if (Test-Path -LiteralPath $c) {
            try {
                $v = & $c --version 2>&1 | Out-String
                if ($v -match 'Python\s+3\.(\d+)') {
                    Add-UserPath (Split-Path -Parent $c)
                    return @{ Path = $c; Version = $v.Trim() }
                }
            } catch { }
        }
    }
    return $null
}

function Invoke-PluginCli {
    param([string]$PythonExe, [string]$SourceRoot, [string]$DataDirectory, [string[]]$CliArgs)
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
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.EnvironmentVariables['PYTHONPATH'] = (Join-Path $SourceRoot 'src')
    $psi.EnvironmentVariables['ANTIGRAVITY_PLUGIN_DATA_DIR'] = $DataDirectory
    $p = New-Object System.Diagnostics.Process
    $p.StartInfo = $psi
    [void]$p.Start()
    $out = $p.StandardOutput.ReadToEnd()
    $err = $p.StandardError.ReadToEnd()
    [void]$p.WaitForExit(180000)
    return @{ Code = $p.ExitCode; Out = $out; Err = $err }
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

function Read-AgentChoice {
    param([string]$Question, [bool]$DefaultYes)
    if ($Silent) { return $DefaultYes }
    $hint = if ($DefaultYes) { '[S/n]' } else { '[s/N]' }
    $answer = ''
    try { $answer = (Read-Host "$Question $hint").Trim() } catch { return $DefaultYes }
    if ([string]::IsNullOrEmpty($answer)) { return $DefaultYes }
    $first = $answer.Substring(0, 1).ToLowerInvariant()
    if ($first -eq 's' -or $first -eq 'y') { return $true }
    if ($first -eq 'n') { return $false }
    return $DefaultYes
}

function Show-SupportMatrix {
    $done = @(
        'Antigravity IDE: proxy local e ajuste do IDE',
        'Gateway local /v1 e /v1/messages',
        'Claude CLI/Desktop: nomes Anthropic e MCP local',
        'OpenCode: opencode.jsonc + provedor do gateway',
        'WorkBuddy AI e Kimi: sincronizacao de modelos',
        'Systray, atualizacao GitHub, aba Lista de MCPs',
        'Testes automaticos: OTP, CSRF, SMTP mockado'
    )
    $experimental = @(
        'Envio real de e-mail (depende de credenciais SMTP)',
        'MCP local na conta online do Claude (login Claude)',
        'Editores VSCode-style adicionais (Cursor, Zed etc.)',
        'NIM local de LLM (Docker/WSL2/GPU NVIDIA)',
        'Presenca online anonima (Worker + D1)'
    )
    $w = 62
    Write-Host ''
    Write-Host ('  ' + ('=' * ($w * 2 + 7))) -ForegroundColor Green
    Write-Host ("  | {0,-$w} | {1,-$w} |" -f 'TESTES FEITOS (validados nesta maquina)', 'EXPERIMENTAL') -ForegroundColor Green
    Write-Host ('  ' + ('-' * ($w * 2 + 7))) -ForegroundColor Green
    $n = [Math]::Max($done.Count, $experimental.Count)
    for ($i = 0; $i -lt $n; $i++) {
        $a = if ($i -lt $done.Count) { $done[$i] } else { '' }
        $b = if ($i -lt $experimental.Count) { $experimental[$i] } else { '' }
        Write-Host ("  | {0,-$w} | {1,-$w} |" -f $a, $b)
    }
    Write-Host ('  ' + ('=' * ($w * 2 + 7))) -ForegroundColor Green
}

# ===========================================================================
# DESINSTALACAO
# ===========================================================================
if ($Uninstall) {
    Write-Step "Desinstalando $ProductName v$Version"
    Stop-TrayProcesses
    $python = Get-PythonExe
    $node = (Get-Command node -ErrorAction SilentlyContinue | Select-Object -First 1)
    $nodeExe = ''
    if ($node) { $nodeExe = $node.Source }
    $addonDir = $AddonPath
    if (-not $addonDir) {
        if (Test-Path (Join-Path $InstallDir 'addon\scripts\desktop-service.mjs')) { $addonDir = Join-Path $InstallDir 'addon' }
        else { $addonDir = Join-Path $HOME 'antigravity-add-model' }
    }
    Stop-AddonService -NodeExe $nodeExe -AddonDir $addonDir
    # restaura IDE (com o IDE fechado)
    if ($nodeExe) {
        $svc = Join-Path $addonDir 'scripts\ide.mjs'
        if (Test-Path -LiteralPath $svc) { try { [void](Invoke-Native -FilePath $nodeExe -Arguments @($svc, 'restore')) } catch { } }
    }
    # registro Run e Aplicativos instalados
    try {
        $rk = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
        if (Get-ItemProperty -Path $rk -Name 'AntigravityPluginCanalqb' -ErrorAction SilentlyContinue) {
            Remove-ItemProperty -Path $rk -Name 'AntigravityPluginCanalqb' -ErrorAction SilentlyContinue
            Write-Ok 'Removida a entrada Iniciar com o Windows'
        }
    } catch { }
    try {
        $uk = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\$AppId"
        if (Test-Path $uk) { Remove-Item -Path $uk -Recurse -Force -ErrorAction SilentlyContinue; Write-Ok 'Removido registro de desinstalacao' }
    } catch { }
    # atalhos
    $paths = @(
        (Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Antigravity plugin canalqb.lnk'),
        (Join-Path $env:USERPROFILE 'Desktop\Antigravity plugin canalqb.lnk'),
        (Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Startup\Antigravity_Proxy.vbs')
    )
    foreach ($p in $paths) { if (Test-Path -LiteralPath $p) { Remove-Item -LiteralPath $p -Force -ErrorAction SilentlyContinue; Write-Ok "Removido: $p" } }
    # arquivos do programa
    if (Test-Path -LiteralPath $InstallDir) {
        try { Remove-Item -LiteralPath $InstallDir -Recurse -Force -ErrorAction Stop; Write-Ok "Removido: $InstallDir" }
        catch { Write-Aviso "Nao foi possivel remover tudo em $InstallDir (processo em uso?): $($_.Exception.Message)" }
    }
    if ($RemoveData) {
        if (Test-Path -LiteralPath $DataDir) { try { Remove-Item -LiteralPath $DataDir -Recurse -Force -ErrorAction Stop; Write-Ok "Dados removidos: $DataDir" } catch { Write-Aviso "Nao foi possivel remover dados em $DataDir" } }
    } else {
        Write-Info "Dados preservados em $DataDir (use -RemoveData para apagar)."
    }
    Write-Host ''
    Write-Host "Desinstalacao concluida." -ForegroundColor Green
    exit 0
}

# ===========================================================================
# INSTALACAO
# ===========================================================================
Write-Host ''
Write-Host '============================================================' -ForegroundColor Cyan
Write-Host "  $ProductName v$Version - Instalador" -ForegroundColor Cyan
Write-Host '============================================================' -ForegroundColor Cyan
Write-Log "Inicio da instalacao v$Version (Port=$Port Silent=$Silent Repair=$Repair)"
if (-not (Test-Path -LiteralPath (Join-Path $RepoRoot 'src\antigravity_plugin\__main__.py'))) {
    Fail "Arquivos do plugin nao encontrados em $RepoRoot. Execute este instalador a partir da pasta do projeto (install\INSTALADOR.ps1)."
}

# --- 1. Pre-requisitos -----------------------------------------------------
Write-Step '1/10 Verificando pre-requisitos (Node.js, Git, Python, Antigravity IDE)'

Add-UserPath 'C:\Program Files\nodejs'
$nodeCmd = Get-Command node -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $nodeCmd) {
    [void](Invoke-Winget -Id 'OpenJS.NodeJS.LTS' -Friendly 'Node.js LTS')
    Add-UserPath 'C:\Program Files\nodejs'
    Refresh-Path
}
if (-not (Test-Cmd 'node')) { Fail 'Node.js 22.13+ e necessario para o proxy local. Instale em https://nodejs.org e rode novamente.' }
$nodeExe = (Get-Command node).Source
$nv = (& node -v).Trim()
$nvOk = $false
try { if ([version]($nv.TrimStart('v')) -ge [version]'22.13.0') { $nvOk = $true } } catch { }
if (-not $nvOk) { Fail "Node.js $nv e menor que 22.13. Atualize em https://nodejs.org." }
Write-Ok "Node.js $nv ($nodeExe)"

Add-UserPath 'C:\Program Files\Git\cmd'
if (-not (Test-Cmd 'git')) {
    [void](Invoke-Winget -Id 'Git.Git' -Friendly 'Git')
    Add-UserPath 'C:\Program Files\Git\cmd'
    Refresh-Path
}
if (-not (Test-Cmd 'git')) { Fail 'Git e necessario para clonar o complemento. Instale em https://git-scm.com/download/win.' }
Write-Ok ("Git " + (& git --version).Trim())

$py = Get-PythonExe
if (-not $py) {
    Write-Aviso 'Python 3.10+ nao encontrado. Tentando instalar Python 3.12 via winget...'
    [void](Invoke-Winget -Id 'Python.Python.3.12' -Friendly 'Python 3.12')
    $py = Get-PythonExe
}
if (-not $py) { Fail 'Python 3.10+ e necessario. Instale em https://www.python.org/downloads/ (marque Add python.exe to PATH) e rode novamente.' }
Write-Ok "Python $($py.Version) ($($py.Path))"
$pythonExe = $py.Path

$ideResources = Get-IdeResources
if ($ideResources) { Write-Ok "Antigravity IDE encontrado: $ideResources" }
else { Write-Aviso 'Antigravity IDE nao encontrado nos caminhos padrao. O plugin sera instalado, mas o ajuste do IDE sera pulado. Instale em https://antigravity.google/download' }

# --- 2. Complemento antigravity-add-model ----------------------------------
Write-Step '2/10 Preparando o complemento antigravity-add-model (proxy local)'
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
        Write-Info "Removendo pasta incompleta do complemento em $AddonPath ..."
        try { Remove-Item -LiteralPath $AddonPath -Recurse -Force -ErrorAction SilentlyContinue } catch { }
    }
    Write-Info "Clonando https://github.com/vahapogut/antigravity-add-model.git em $AddonPath ..."
    $pai = Split-Path -Parent $AddonPath
    if ($pai -and -not (Test-Path $pai)) { New-Item -ItemType Directory -Path $pai -Force | Out-Null }
    $cloneCode = Invoke-Native -FilePath 'git' -Arguments @('clone', 'https://github.com/vahapogut/antigravity-add-model.git', $AddonPath)
    if ($cloneCode -ne 0) { Fail 'git clone do complemento falhou. Verifique a internet e tente novamente.' }
    $addonNeedsBuild = $true
}
if ($Repair -or $addonNeedsBuild -or -not (Test-Path (Join-Path $AddonPath 'node_modules'))) {
    Write-Info 'Instalando dependencias do complemento (npm ci --ignore-scripts)...'
    $npmCode = Invoke-Native -FilePath 'npm' -Arguments @('ci', '--ignore-scripts') -WorkDir $AddonPath
    if ($npmCode -ne 0) { Fail 'npm ci do complemento falhou.' }
    Write-Info 'Compilando o complemento (npm run build)...'
    $buildCode = Invoke-Native -FilePath 'npm' -Arguments @('run', 'build') -WorkDir $AddonPath
    if ($buildCode -ne 0) { Fail 'npm run build do complemento falhou.' }
}
if (-not (Test-Path (Join-Path $AddonPath 'dist\standaloneService.js'))) { Fail 'Compilacao do complemento ausente.' }
Write-Ok "Complemento pronto em $AddonPath"

# --- 3. Parar instancias existentes ----------------------------------------
Write-Step '3/10 Parando instancias existentes'
Stop-TrayProcesses
# encerra proxy antigo (qualquer porta) de forma limpa
Stop-AddonService -NodeExe $nodeExe -AddonDir $AddonPath
# remove VBS antigo de startup que fixava a porta 50999 (substituido pelo systray do plugin)
$oldVbs = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Startup\Antigravity_Proxy.vbs'
if (Test-Path -LiteralPath $oldVbs) { Remove-Item -LiteralPath $oldVbs -Force -ErrorAction SilentlyContinue; Write-Ok 'Removido VBS antigo de startup (porta fixa)' }
Write-Ok 'Instancias anteriores encerradas'

# --- 4. Ajuste do Antigravity IDE ------------------------------------------
Write-Step '4/10 Aplicando ajuste do Antigravity IDE'
if ($ideResources) {
    $ideProc = Get-Process -Name 'Antigravity IDE' -ErrorAction SilentlyContinue
    if ($ideProc) { Write-Aviso 'Feche o Antigravity IDE para garantir que o ajuste seja aplicado.' }
    Push-Location $AddonPath
    try {
        if ($Repair -or -not (Test-Path -LiteralPath (Join-Path $env:APPDATA 'Antigravity IDE\User\settings.json'))) {
            Write-Info 'Executando ide.mjs apply...'
        }
        $checkCode = Invoke-Native -FilePath $nodeExe -Arguments @('scripts\ide.mjs', 'check') -WorkDir $AddonPath
        if ($checkCode -ne 0) { Fail 'ide.mjs check recusou a versao instalada do Antigravity IDE.' }
        $applyCode = Invoke-Native -FilePath $nodeExe -Arguments @('scripts\ide.mjs', 'apply', '--port', $Port) -WorkDir $AddonPath
        if ($applyCode -ne 0) { Fail 'ide.mjs apply falhou. Feche o Antigravity IDE e rode novamente.' }
        Write-Ok "IDE apontando para http://127.0.0.1:$Port"
    } finally { Pop-Location }
} else {
    Write-Aviso 'Antigravity IDE ausente: ajuste do IDE pulado.'
}

# --- 5. Copiar arquivos do plugin -------------------------------------------
Write-Step '5/10 Copiando o plugin para a pasta de instalacao'
if (-not (Test-Path -LiteralPath $InstallDir)) { New-Item -ItemType Directory -Path $InstallDir -Force | Out-Null }
$dirs = @(
    (Join-Path $RepoRoot 'src'),
    (Join-Path $RepoRoot 'tray'),
    (Join-Path $RepoRoot 'assets'),
    (Join-Path $RepoRoot 'install')
)
foreach ($d in $dirs) {
    if (-not (Test-Path -LiteralPath $d)) { continue }
    $dest = Join-Path $InstallDir (Split-Path -Leaf $d)
    if (Test-Path -LiteralPath $dest) { Remove-Item -LiteralPath $dest -Recurse -Force -ErrorAction SilentlyContinue }
    Copy-Item -LiteralPath $d -Destination $dest -Recurse -Force -Exclude '__pycache__'
}
# remove __pycache__ copiado
Get-ChildItem -Path $InstallDir -Recurse -Directory -Filter '__pycache__' -ErrorAction SilentlyContinue | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
foreach ($f in @('VERSION', 'README.md', 'LEIA-ME.txt', 'CHANGELOG.md', 'LICENSE')) {
    $src = Join-Path $RepoRoot $f
    if (Test-Path -LiteralPath $src) { Copy-Item -LiteralPath $src -Destination (Join-Path $InstallDir $f) -Force }
}
Write-Ok "Arquivos copiados para $InstallDir"
if ($AddonPath.StartsWith($InstallDir, [System.StringComparison]::OrdinalIgnoreCase)) {
    Write-Info "Complemento permanece em $AddonPath (dentro da instalacao)."
}

# --- 6. Inicializar banco/migracao e apontar para o instalador -------------
Write-Step '6/10 Inicializando configuracao, migracao e tokens'
$initArgs = @('init', '--port', [string]$Port, '--addon-path', $AddonPath, '--addon-data-dir', $AddonDataDir, '--json')
$res = Invoke-PluginCli -PythonExe $pythonExe -SourceRoot $InstallDir -DataDirectory $DataDir -CliArgs $initArgs
if ($res.Code -ne 0) {
    Write-Host $res.Out
    Write-Host $res.Err -ForegroundColor Red
    Fail 'Falha ao inicializar o plugin (init).'
}
try {
    $j = $res.Out | ConvertFrom-Json
    Write-Ok ("Plugin inicializado (porta $($j.port)); modelos/credenciais migrados do complemento quando existiam.")
} catch { Write-Ok 'Plugin inicializado.' }
# marca o commit atual do GitHub como baseline para a atualizacao automatica da systray
try { [void](Invoke-PluginCli -PythonExe $pythonExe -SourceRoot $InstallDir -DataDirectory $DataDir -CliArgs @('update', '--mark-current', '--json')) } catch { }

# --- 7. Iniciar com o Windows + atalhos + Aplicativos instalados -----------
Write-Step '7/10 Registrando Iniciar com o Windows, atalhos e desinstalador'
$res = Invoke-PluginCli -PythonExe $pythonExe -SourceRoot $InstallDir -DataDirectory $DataDir -CliArgs @('startup', 'on', '--json')
if ($res.Code -eq 0) { Write-Ok 'Iniciar com o Windows ativado (HKCU Run)' } else { Write-Aviso 'Nao foi possivel registrar Iniciar com o Windows.' }

$trayScript = Join-Path $InstallDir 'tray\antigravity_tray.ps1'
$iconPath = Join-Path $InstallDir 'assets\tray.ico'
$startMenuLnk = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Antigravity plugin canalqb.lnk'
try {
    New-Shortcut -LnkPath $startMenuLnk -Target 'powershell.exe' -Arguments ('-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "' + $trayScript + '"') -WorkingDir $InstallDir -IconPath $iconPath -Description "$ProductName v$Version"
    Write-Ok "Atalho no Menu Iniciar criado"
} catch { Write-Aviso "Falha ao criar atalho no Menu Iniciar: $($_.Exception.Message)" }
if ($DesktopShortcut) {
    $deskLnk = Join-Path $env:USERPROFILE 'Desktop\Antigravity plugin canalqb.lnk'
    try {
        New-Shortcut -LnkPath $deskLnk -Target 'powershell.exe' -Arguments ('-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "' + $trayScript + '"') -WorkingDir $InstallDir -IconPath $iconPath -Description "$ProductName v$Version"
        Write-Ok 'Atalho na Area de Trabalho criado'
    } catch { Write-Aviso "Falha ao criar atalho na Area de Trabalho: $($_.Exception.Message)" }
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
    Write-Ok '"Aplicativos instalados" registrado (DisplayName/DisplayVersion/UninstallString)'
} catch { Write-Aviso "Falha ao registrar desinstalador: $($_.Exception.Message)" }

# --- 8. Deteccao e escolha interativa de agentes ---------------------------
Write-Step '8/10 Detectando agentes e escolhendo integracoes'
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

if ($Silent) {
    $useClaude = $claudePresent
    $useOpencode = $opencodePresent
} else {
    Write-Host '  Agentes detectados neste computador:' -ForegroundColor Cyan
    Write-Host '  - Antigravity IDE (obrigatorio, selecionado por padrao)'
    if ($claudePresent) { Write-Host '  - Claude (CLI e/ou Desktop)' }
    if ($opencodePresent) { Write-Host '  - OpenCode' }
    if ($workbuddyPresent) { Write-Host '  - WorkBuddy AI (sincronizacao automatica de modelos)' }
    if ($kimiPresent) { Write-Host '  - Kimi Code (sincronizacao automatica de modelos)' }
    if (-not ($claudePresent -or $opencodePresent -or $workbuddyPresent -or $kimiPresent)) {
        Write-Host '  - Nenhum outro agente detectado.'
    }
    $useClaude = $false
    $useOpencode = $false
    if ($claudePresent) { $useClaude = Read-AgentChoice '  Integrar Claude (CLI e Desktop) ao gateway local?' $true }
    if ($opencodePresent) { $useOpencode = Read-AgentChoice '  Integrar OpenCode (opencode.jsonc) ao gateway local?' $true }
    if ($workbuddyPresent) { [void](Read-AgentChoice '  Manter WorkBuddy AI sincronizado com os modelos liberados?' $true) }
    if ($kimiPresent) { [void](Read-AgentChoice '  Manter Kimi Code sincronizado com os modelos liberados?' $true) }
    Show-SupportMatrix
}
Write-Log ("Agentes detectados: Claude=$claudePresent OpenCode=$opencodePresent WorkBuddy=$workbuddyPresent Kimi=$kimiPresent; selecionados: Claude=$useClaude OpenCode=$useOpencode")
$sel = 'Antigravity IDE'
if ($useClaude) { $sel += ', Claude' }
if ($useOpencode) { $sel += ', OpenCode' }
Write-Ok "Integracoes selecionadas: $sel"

# --- 9. Iniciar o plugin ---------------------------------------------------
Write-Step '9/10 Iniciando o plugin'
if ($NoLaunch) {
    Write-Aviso '-NoLaunch usado: systray/servico nao foram iniciados.'
} else {
    # sobe o proxy na porta escolhida via CLI (systray tambem garante ao iniciar)
    $res = Invoke-PluginCli -PythonExe $pythonExe -SourceRoot $InstallDir -DataDirectory $DataDir -CliArgs @('service', 'start', '--json')
    if ($res.Code -eq 0) { Write-Ok "Proxy/servico iniciado na porta $Port" } else { Write-Aviso 'Proxy nao iniciou automaticamente; o systray tentara ao abrir.' }
    $res = Invoke-PluginCli -PythonExe $pythonExe -SourceRoot $InstallDir -DataDirectory $DataDir -CliArgs @('ensure-server')
    Write-Ok 'Interface local (Provedores e Modelos) iniciada'
    if ($useClaude) {
        $res = Invoke-PluginCli -PythonExe $pythonExe -SourceRoot $InstallDir -DataDirectory $DataDir -CliArgs @('integrate-claude', '--json')
        if ($res.Code -eq 0) { Write-Ok 'Claude (CLI e Desktop) integrado ao gateway local' } else { Write-Aviso 'Integracao do Claude nao concluida; execute integrate-claude manualmente.' }
    }
    if ($useOpencode) {
        $res = Invoke-PluginCli -PythonExe $pythonExe -SourceRoot $InstallDir -DataDirectory $DataDir -CliArgs @('sync-opencode', '--json')
        if ($res.Code -eq 0) { Write-Ok 'OpenCode (opencode.jsonc) validado/corrigido e integrado ao gateway local' } else { Write-Aviso 'OpenCode nao detectado ou JSONC com erro; use a aba Modelos no Antigravity para revisar.' }
    }
    try {
        $vbs = Join-Path $InstallDir 'tray\launch_tray.vbs'
        Start-Process -FilePath 'wscript.exe' -ArgumentList ('"' + $vbs + '"')
        Write-Ok 'Systray iniciado'
    } catch { Write-Aviso "Falha ao iniciar o systray: $($_.Exception.Message)" }
}

# --- 10. Validacao final ---------------------------------------------------
Write-Step '9/10 Validacao final'
$res = Invoke-PluginCli -PythonExe $pythonExe -SourceRoot $InstallDir -DataDirectory $DataDir -CliArgs @('status', '--json')
if ($res.Out) {
    try {
        $st = $res.Out | ConvertFrom-Json
        Write-Host ("  Produto: {0} v{1}" -f $st.product, $st.version)
        Write-Host ("  Porta: {0} | Servico: {1}" -f $st.port, $st.service.status)
        Write-Host ("  Fornecedores: {0} | Credenciais: {1} | Modelos: {2} (ativos {3})" -f $st.counts.providers, $st.counts.credentials, $st.counts.models, $st.counts.models_active)
    } catch { }
}
Write-Host ''
Write-Host '============================================================' -ForegroundColor Green
Write-Host "  $ProductName v$Version instalado com sucesso." -ForegroundColor Green
Write-Host '============================================================' -ForegroundColor Green
Write-Host "  Instalacao : $InstallDir"
Write-Host "  Dados      : $DataDir"
Write-Host "  Interface  : http://127.0.0.1:50998/"
Write-Host "  Gateway IA : http://127.0.0.1:50998/v1  (OpenAI compativel: WorkBuddyAI e editores VSCode-style)" -ForegroundColor Cyan
Write-Host "  Editores   : aba 'Editores de IA' detecta WorkBuddyAI e editores VSCode-style instalados" -ForegroundColor Cyan
Write-Host "  Proxy IDE  : http://127.0.0.1:$Port"
Write-Host "  LEIA-ME    : $(Join-Path $InstallDir 'LEIA-ME.txt')"
Write-Host ''
Write-Host '  O icone "Antigravity plugin canalqb" esta na area de notificacao (systray).' -ForegroundColor Cyan
Write-Host '  Clique esquerdo abre a interface; clique direito abre o menu (porta, servico, etc.).' -ForegroundColor Cyan
Write-Host '  Desinstalar: Configuracoes do Windows > Aplicativos instalados > Antigravity plugin canalqb' -ForegroundColor Cyan
Write-Host ''
if (-not $Silent -and -not $NoLaunch) {
    try { Start-Process (Join-Path $InstallDir 'LEIA-ME.txt') } catch { }
}
exit 0
