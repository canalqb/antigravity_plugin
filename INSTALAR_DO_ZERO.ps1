#Requires -Version 5.1
<#
.SYNOPSIS
    Instalador completo do zero: Antigravity IDE + proxy local (antigravity-add-model)
    com modelos NVIDIA e TokenRouter em http://127.0.0.1:50999.

.DESCRIPTION
    Para um Windows recem-formatado (ou para reparar uma instalacao existente).
    O script:
      1. valida/instala Node.js 22.13+, Git, Python (opcional) e procura o Antigravity IDE;
      2. adiciona pastas necessarias ao PATH do usuario quando preciso;
      3. clona e compila o repositorio antigravity-add-model;
      4. aplica o ajuste do IDE (jetski.cloudCodeUrl = http://127.0.0.1:50999);
      5. grava os modelos em %USERPROFILE%\.gemini\antigravity\custom_models.json
         (pede as chaves NVIDIA e TokenRouter se ainda nao existirem);
      6. repara custom_model_identities.json se houver indice invalido;
      7. sobe o proxy local;
      8. cria o VBS de auto-inicializacao na pasta Startup do Windows;
      9. valida tudo no final (doctor, ide status, fetchAvailableModels).

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\INSTALAR_DO_ZERO.ps1

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\INSTALAR_DO_ZERO.ps1 -NvidiaKey "nvapi-..." -TokenRouterKey "sk-..."

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\INSTALAR_DO_ZERO.ps1 -Remover

.PARAMETER Remover
    Reverte: restaura o settings do IDE, para o proxy e remove o VBS de startup.

.PARAMETER Force
    Reescreve custom_models.json a partir do catalogo do script (sobrescreve o atual).
    Um backup datado do arquivo atual e feito antes.

.PARAMETER NoWinget
    Nao tenta instalar ferramentas ausentes via winget (apenas valida e orienta).

.PARAMETER SkipPythonDeps
    Nao instala os pacotes Python opcionais (pymupdf, pypdf, pytesseract, etc.).

.PARAMETER SkipStartup
    Nao cria o VBS de auto-inicializacao com o Windows.

.PARAMETER ComFabrica
    Tambem registra a fabrica de posts (iniciar_fabrica.bat) no logon do Windows.

.PARAMETER SkipService
    Nao sobe o proxy ao final (as chaves ficam em texto puro ate o proximo start).

.PARAMETER Repatch
    Forca a reaplicacao do ajuste no IDE (com o IDE fechado).
#>
[CmdletBinding()]
param(
    [string]$AddonPath = (Join-Path $HOME 'antigravity-add-model'),
    [string]$DataDir = (Join-Path $HOME '.gemini\antigravity'),
    [string]$NvidiaKey = '',
    [string]$TokenRouterKey = '',
    [switch]$Force,
    [switch]$Remover,
    [switch]$NoWinget,
    [switch]$SkipPythonDeps,
    [switch]$SkipStartup,
    [switch]$ComFabrica,
    [switch]$SkipService,
    [switch]$Repatch
)

$ErrorActionPreference = 'Stop'
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }

# ---------------------------------------------------------------------------
# Funcoes auxiliares
# ---------------------------------------------------------------------------
function Write-Titulo([string]$Texto) {
    Write-Host ''
    Write-Host "=== $Texto ===" -ForegroundColor Cyan
}
function Write-Ok([string]$Texto) { Write-Host "  [ok] $Texto" -ForegroundColor Green }
function Write-Info([string]$Texto) { Write-Host "  [info] $Texto" -ForegroundColor Gray }
function Write-Aviso([string]$Texto) { Write-Host "  [aviso] $Texto" -ForegroundColor Yellow }
function Fail([string]$Texto) {
    Write-Host "  [ERRO] $Texto" -ForegroundColor Red
    exit 1
}

function Test-CommandExists([string]$Nome) {
    return [bool](Get-Command $Nome -ErrorAction SilentlyContinue)
}

function Update-SessionPath {
    $maquina = [Environment]::GetEnvironmentVariable('Path', 'Machine')
    $usuario = [Environment]::GetEnvironmentVariable('Path', 'User')
    $partes = @()
    if ($maquina) { $partes += $maquina }
    if ($usuario) { $partes += $usuario }
    $env:Path = ($partes -join ';')
}

function Add-UserPath([string]$Dir) {
    if (-not $Dir -or -not (Test-Path -LiteralPath $Dir)) { return }
    $userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
    if ($null -eq $userPath) { $userPath = '' }
    $partes = @($userPath -split ';' | Where-Object { $_ -and $_.Trim() -ne '' })
    $comparador = [System.StringComparer]::OrdinalIgnoreCase
    $jaExiste = $false
    foreach ($p in $partes) {
        if ($comparador.Equals($p.TrimEnd('\'), $Dir.TrimEnd('\'))) { $jaExiste = $true; break }
    }
    if (-not $jaExiste) {
        $novo = if ($userPath.Trim().Length -gt 0) { $userPath.TrimEnd(';') + ';' + $Dir } else { $Dir }
        [Environment]::SetEnvironmentVariable('Path', $novo, 'User')
        Write-Ok "PATH do usuario atualizado: + $Dir"
    } else {
        Write-Info "PATH do usuario ja contem: $Dir"
    }
    if (-not (($env:Path -split ';') -contains $Dir)) {
        $env:Path = $env:Path.TrimEnd(';') + ';' + $Dir
    }
}

function Write-TextFileNoBom([string]$Caminho, [string]$Texto) {
    $pai = Split-Path -Parent $Caminho
    if ($pai -and -not (Test-Path -LiteralPath $pai)) {
        New-Item -ItemType Directory -Path $pai -Force | Out-Null
    }
    [System.IO.File]::WriteAllText($Caminho, $Texto, (New-Object System.Text.UTF8Encoding($false)))
}

function Read-TextFileSemBom([string]$Caminho) {
    $txt = [System.IO.File]::ReadAllText($Caminho)
    if ($txt.Length -gt 0 -and $txt[0] -eq [char]0xFEFF) { $txt = $txt.Substring(1) }
    return $txt
}

function Backup-Arquivo([string]$Caminho, [string]$Sufixo) {
    if (Test-Path -LiteralPath $Caminho) {
        $destino = "$Caminho.bak-$Sufixo"
        Copy-Item -LiteralPath $Caminho -Destination $destino -Force
        return $destino
    }
    return $null
}

function Invoke-WingetInstall([string]$Id, [string]$Nome) {
    if ($NoWinget) {
        Write-Aviso "$Nome ausente e -NoWinget foi usado. Instale manualmente."
        return $false
    }
    if (-not (Test-CommandExists 'winget')) {
        Write-Aviso "$Nome ausente e winget nao esta disponivel. Instale manualmente."
        return $false
    }
    Write-Info "Instalando $Nome via winget ($Id)..."
    & winget install --id $Id -e --accept-package-agreements --accept-source-agreements --silent 2>&1 | Out-Host
    Update-SessionPath
    return $true
}

# ---------------------------------------------------------------------------
# Modo remocao / reversao
# ---------------------------------------------------------------------------
if ($Remover) {
    Write-Titulo 'Reversao da instalacao do proxy do Antigravity'
    if (Test-Path (Join-Path $AddonPath 'scripts\ide.mjs')) {
        Write-Info 'Restaurando settings do IDE (precisa estar fechado)...'
        Push-Location $AddonPath
        try { & node 'scripts\ide.mjs' restore | Out-Host } finally { Pop-Location }
    } else {
        Write-Aviso "Complemento nao encontrado em $AddonPath; pulando ide.mjs restore."
    }
    if (Test-Path (Join-Path $AddonPath 'scripts\desktop-service.mjs')) {
        Push-Location $AddonPath
        try { & node 'scripts\desktop-service.mjs' stop | Out-Host } finally { Pop-Location }
    }
    $startupDir = [Environment]::GetFolderPath('Startup')
    $vbs = Join-Path $startupDir 'Antigravity_Proxy.vbs'
    if (Test-Path $vbs) { Remove-Item $vbs -Force; Write-Ok "Removido: $vbs" }
    $regPath = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
    if (Get-ItemProperty -Path $regPath -Name 'FabricaPosts' -ErrorAction SilentlyContinue) {
        Remove-ItemProperty -Path $regPath -Name 'FabricaPosts' -ErrorAction SilentlyContinue
        Write-Ok 'Removida a entrada de registro FabricaPosts'
    }
    Write-Info "Arquivos de modelos/chaves permanecem em $DataDir (apague manualmente se quiser)."
    Write-Host ''
    Write-Host 'Reversao concluida.' -ForegroundColor Green
    exit 0
}

Write-Host ''
Write-Host '============================================================' -ForegroundColor Cyan
Write-Host '  Antigravity IDE + modelos NVIDIA/TokenRouter - do zero' -ForegroundColor Cyan
Write-Host '============================================================' -ForegroundColor Cyan

# ---------------------------------------------------------------------------
# 1) Node.js 22.13+
# ---------------------------------------------------------------------------
Write-Titulo '1/10 Validando Node.js (minimo 22.13)'
$nodeCmd = Get-Command node -ErrorAction SilentlyContinue
if (-not $nodeCmd) {
    # tenta caminho padrao antes de instalar
    $nodePadrao = 'C:\Program Files\nodejs'
    if (Test-Path (Join-Path $nodePadrao 'node.exe')) { Add-UserPath $nodePadrao; Update-SessionPath }
}
if (-not (Test-CommandExists 'node')) {
    [void](Invoke-WingetInstall -Id 'OpenJS.NodeJS.LTS' -Nome 'Node.js LTS')
    Update-SessionPath
    if (-not (Test-Path 'C:\Program Files\nodejs')) { }
    if (Test-Path 'C:\Program Files\nodejs\node.exe') { Add-UserPath 'C:\Program Files\nodejs'; Update-SessionPath }
}
if (-not (Test-CommandExists 'node')) {
    Fail 'Node.js nao encontrado. Instale 22.13+ em https://nodejs.org e rode o script de novo.'
}
$nodeVer = (& node -v).Trim()
$nodeSemV = $nodeVer.TrimStart('v')
$nodeVersion = $null
try { $nodeVersion = [version]$nodeSemV } catch { }
if (-not $nodeVersion -or $nodeVersion -lt [version]'22.13.0') {
    Fail "Node.js $nodeVer e menor que 22.13. Atualize em https://nodejs.org e rode o script de novo."
}
$nodeExe = (Get-Command node).Source
Write-Ok "Node.js $nodeVer em $nodeExe"
if (-not (Test-CommandExists 'npm')) { Fail 'npm nao encontrado (instale junto com o Node).' }
Write-Ok ("npm " + (& npm -v).Trim())

# ---------------------------------------------------------------------------
# 2) Git
# ---------------------------------------------------------------------------
Write-Titulo '2/10 Validando Git'
if (-not (Test-CommandExists 'git')) {
    if (Test-Path 'C:\Program Files\Git\cmd\git.exe') {
        Add-UserPath 'C:\Program Files\Git\cmd'
        Update-SessionPath
    }
}
if (-not (Test-CommandExists 'git')) {
    [void](Invoke-WingetInstall -Id 'Git.Git' -Nome 'Git')
    if (Test-Path 'C:\Program Files\Git\cmd\git.exe') { Add-UserPath 'C:\Program Files\Git\cmd'; Update-SessionPath }
}
if (-not (Test-CommandExists 'git')) {
    Fail 'Git nao encontrado. Instale em https://git-scm.com/download/win e rode o script de novo.'
}
Write-Ok ("Git " + (& git --version).Trim())

# ---------------------------------------------------------------------------
# 3) Python (opcional, usado pela fabrica de posts) + Tesseract (opcional)
# ---------------------------------------------------------------------------
Write-Titulo '3/10 Validando Python (opcional) e Tesseract'
$pythonOk = $false
if (Test-CommandExists 'python') {
    try { $pyv = (& python --version 2>&1 | Out-String).Trim() } catch { $pyv = '' }
    if ($pyv -match 'Python\s+3\.') {
        $pythonOk = $true
        Write-Ok "$pyv"
    }
}
if (-not $pythonOk) {
    if ($env:LOCALAPPDATA) {
        $pyDir = Join-Path $env:LOCALAPPDATA 'Python\bin'
        if (Test-Path (Join-Path $pyDir 'python.exe')) { Add-UserPath $pyDir; Update-SessionPath }
    }
    if ((-not $pythonOk) -and (Test-CommandExists 'python')) {
        try { $pyv = (& python --version 2>&1 | Out-String).Trim() } catch { $pyv = '' }
        if ($pyv -match 'Python\s+3\.') { $pythonOk = $true; Write-Ok $pyv }
    }
}
if (-not $pythonOk) {
    Write-Aviso 'Python nao encontrado. Tentando instalar Python 3.12 via winget (opcional)...'
    [void](Invoke-WingetInstall -Id 'Python.Python.3.12' -Nome 'Python 3.12')
    Update-SessionPath
    if (Test-CommandExists 'python') {
        try { $pyv = (& python --version 2>&1 | Out-String).Trim() } catch { $pyv = '' }
        if ($pyv -match 'Python\s+3\.') { $pythonOk = $true; Write-Ok $pyv }
    }
}
if (-not $pythonOk) {
    Write-Aviso 'Python segue ausente. O proxy do Antigravity NAO precisa de Python; apenas a fabrica de posts usa.'
} elseif (-not $SkipPythonDeps) {
    Write-Info 'Instalando pacotes Python opcionais (pymupdf, pypdf, pytesseract, etc.)...'
    try {
        & python -m pip install --quiet --upgrade pip pytesseract pypdf pymupdf pillow requests beautifulsoup4 lxml python-dotenv 2>&1 | Out-Host
        Write-Ok 'Pacotes Python opcionais instalados.'
    } catch {
        Write-Aviso "Nao foi possivel instalar os pacotes Python opcionais: $($_.Exception.Message)"
    }
}
if (Test-CommandExists 'tesseract') {
    Write-Ok ("Tesseract-OCR: " + (Get-Command tesseract).Source)
} elseif (Test-Path 'C:\Program Files\Tesseract-OCR\tesseract.exe') {
    Add-UserPath 'C:\Program Files\Tesseract-OCR'
    Update-SessionPath
    Write-Ok 'Tesseract-OCR encontrado e adicionado ao PATH.'
} else {
    Write-Info 'Tesseract-OCR ausente (opcional; so para OCR de paginas).'
}

# ---------------------------------------------------------------------------
# 4) Antigravity IDE
# ---------------------------------------------------------------------------
Write-Titulo '4/10 Procurando o Antigravity IDE'
$ideCandidatos = @(
    (Join-Path $env:LOCALAPPDATA 'Programs\Antigravity IDE\Antigravity IDE.exe'),
    (Join-Path $env:ProgramFiles 'Antigravity IDE\Antigravity IDE.exe'),
    (Join-Path ${env:ProgramFiles(x86)} 'Antigravity IDE\Antigravity IDE.exe')
)
$ideExe = $null
foreach ($c in $ideCandidatos) {
    if ($c -and (Test-Path -LiteralPath $c)) { $ideExe = $c; break }
}
if (-not $ideExe) {
    Write-Aviso 'Antigravity IDE nao encontrado nos caminhos padrao.'
    Write-Host ''
    Write-Host '  Instale o Antigravity IDE primeiro: https://antigravity.google/download' -ForegroundColor Yellow
    Write-Host '  Depois rode este script novamente.' -ForegroundColor Yellow
    exit 1
}
$ideResources = Join-Path (Split-Path -Parent $ideExe) 'resources'
Write-Ok "Antigravity IDE: $ideExe"
Write-Info "Resources: $ideResources"
if (-not (Test-Path -LiteralPath $ideResources)) {
    Write-Aviso "Pasta resources nao encontrada em $ideResources"
}

# ---------------------------------------------------------------------------
# 5) Clonar e compilar o complemento
# ---------------------------------------------------------------------------
Write-Titulo '5/10 Obtendo o complemento antigravity-add-model'
if (-not (Test-Path -LiteralPath $AddonPath)) {
    $pai = Split-Path -Parent $AddonPath
    if ($pai -and -not (Test-Path -LiteralPath $pai)) { New-Item -ItemType Directory -Path $pai -Force | Out-Null }
    Write-Info "Clonando https://github.com/vahapogut/antigravity-add-model.git em $AddonPath ..."
    & git clone https://github.com/vahapogut/antigravity-add-model.git $AddonPath 2>&1 | Out-Host
    if ($LASTEXITCODE -ne 0) { Fail 'git clone falhou. Verifique a internet e rode de novo.' }
    Write-Ok "Repositorio clonado em $AddonPath"
} else {
    Write-Info "Repositorio ja existe em $AddonPath"
}
$modulos = Join-Path $AddonPath 'node_modules'
$runtime = Join-Path $AddonPath 'dist\standaloneService.js'
Push-Location $AddonPath
try {
    if ($Force -or -not (Test-Path -LiteralPath $modulos)) {
        Write-Info 'Instalando dependencias (npm ci --ignore-scripts)...'
        & npm ci --ignore-scripts 2>&1 | Out-Host
        if ($LASTEXITCODE -ne 0) { Fail 'npm ci falhou.' }
        Write-Ok 'Dependencias instaladas.'
    } else {
        Write-Info 'node_modules ja presente.'
    }
    if ($Force -or -not (Test-Path -LiteralPath $runtime)) {
        Write-Info 'Compilando (npm run build)...'
        & npm run build 2>&1 | Out-Host
        if ($LASTEXITCODE -ne 0) { Fail 'npm run build falhou.' }
        Write-Ok 'Compilacao concluida (dist/).'
    } else {
        Write-Info 'dist/ ja compilado.'
    }
} finally { Pop-Location }

# ---------------------------------------------------------------------------
# 6) Aplicar o ajuste no IDE
# ---------------------------------------------------------------------------
Write-Titulo '6/10 Aplicando o ajuste do IDE (settings.json)'
Push-Location $AddonPath
try {
    $statusTxt = (& node 'scripts\ide.mjs' status 2>&1 | Out-String)
    $jaAplicado = $false
    try {
        $statusObj = $statusTxt | ConvertFrom-Json
        if ($statusObj.applied -eq $true) { $jaAplicado = $true }
    } catch { }

    if ($Repatch -or -not $jaAplicado) {
        $ideRodando = Get-Process -Name 'Antigravity IDE' -ErrorAction SilentlyContinue
        if ($ideRodando) {
            Write-Aviso 'O Antigravity IDE parece estar aberto. Feche-o antes de aplicar o ajuste.'
        }
        Write-Info 'Executando node scripts\ide.mjs check...'
        & node 'scripts\ide.mjs' check 2>&1 | Out-Host
        if ($LASTEXITCODE -ne 0) {
            Fail 'ide.mjs check recusou a versao do IDE. Atualize o complemento (git pull; npm ci --ignore-scripts; npm run build) ou aguarde suporte.'
        }
        Write-Info 'Executando node scripts\ide.mjs apply...'
        & node 'scripts\ide.mjs' apply 2>&1 | Out-Host
        if ($LASTEXITCODE -ne 0) { Fail 'ide.mjs apply falhou. Feche o IDE e rode de novo.' }
    } else {
        Write-Info 'Ajuste ja estava aplicado (use -Repatch para reaplicar).'
    }
    $statusTxt = (& node 'scripts\ide.mjs' status 2>&1 | Out-String)
    Write-Host $statusTxt
    if ($statusTxt -notmatch '"applied":\s*true') {
        Write-Aviso 'Nao foi possivel confirmar applied=true no ide.mjs status.'
    } else {
        Write-Ok 'IDE configurado para usar http://127.0.0.1:50999'
    }
} finally { Pop-Location }

# ---------------------------------------------------------------------------
# 7) Modelos e chaves (custom_models.json) + identidades
# ---------------------------------------------------------------------------
Write-Titulo '7/10 Configurando modelos e chaves'
if (-not (Test-Path -LiteralPath $DataDir)) { New-Item -ItemType Directory -Path $DataDir -Force | Out-Null }
$modelsFile = Join-Path $DataDir 'custom_models.json'
$identFile = Join-Path $DataDir 'custom_model_identities.json'

function Get-SecureInput([string]$Prompt) {
    $sec = Read-Host $Prompt -AsSecureString
    if ($null -eq $sec) { return '' }
    return (New-Object System.Net.NetworkCredential('', $sec)).Password
}

if ((Test-Path -LiteralPath $modelsFile) -and (-not $Force)) {
    Write-Info "custom_models.json ja existe em $modelsFile (use -Force para reescrever)."
    try {
        $j = (Read-TextFileSemBom $modelsFile) | ConvertFrom-Json
        $qtd = @($j.models).Count
        Write-Ok "Modelos cadastrados: $qtd"
    } catch {
        Write-Aviso "custom_models.json parece invalido: $($_.Exception.Message)"
    }
} else {
    if (-not [string]::IsNullOrWhiteSpace($NvidiaKey)) {
        $chaveNvidia = $NvidiaKey
    } else {
        $chaveNvidia = Get-SecureInput 'Cole a chave NVIDIA (nvapi-...) e tecle Enter (ou Enter vazio para pular)'
    }
    if (-not [string]::IsNullOrWhiteSpace($TokenRouterKey)) {
        $chaveTokenRouter = $TokenRouterKey
    } else {
        $chaveTokenRouter = Get-SecureInput 'Cole a chave TokenRouter (sk-...) e tecle Enter (ou Enter vazio para pular)'
    }
    $nvidiaOk = -not [string]::IsNullOrWhiteSpace($chaveNvidia)
    $trOk = -not [string]::IsNullOrWhiteSpace($chaveTokenRouter)
    $kNv = ''; $eNv = $false
    if ($nvidiaOk) { $kNv = $chaveNvidia; $eNv = $true }
    $kTr = ''; $eTr = $false
    if ($trOk) { $kTr = $chaveTokenRouter; $eTr = $true }

    if (Test-Path -LiteralPath $modelsFile) {
        $bkp = Backup-Arquivo $modelsFile ((Get-Date -Format 'yyyyMMdd-HHmmss') + '-antes-do-zero')
        Write-Info "Backup do custom_models.json atual: $bkp"
    }

    $modelos = @(
        [ordered]@{
            name = 'models/nvidia-nemotron'
            displayName = 'NVIDIA Nemotron'
            description = 'Modelo gratuito NVIDIA para teste'
            provider = 'custom'
            apiFormat = 'openai'
            apiUrl = 'https://integrate.api.nvidia.com/v1'
            apiKey = $kNv
            externalModelName = 'nvidia/nemotron-3-super-120b-a12b'
            enabled = $eNv
            timeout = 1800000
            contextWindow = 1048576
            maxOutputTokens = 32768
            supportsVision = $false
            supportsThinking = $true
            encrypted = $false
        },
        [ordered]@{
            name = 'models/glm-5.3-flash'
            displayName = 'GLM 5.3 Flash (320B, mistura de especialistas, multimodal)'
            description = 'Modelo NVIDIA com visao'
            provider = 'nvidia'
            apiFormat = 'openai'
            apiUrl = 'https://integrate.api.nvidia.com/v1'
            apiKey = $kNv
            externalModelName = 'z-ai/glm-5.3-flash'
            enabled = $eNv
            timeout = 1800000
            contextWindow = 262144
            maxOutputTokens = 65536
            supportsVision = $true
            supportsThinking = $true
            encrypted = $false
        },
        [ordered]@{
            name = 'models/mistral-large-4'
            displayName = 'Mistral Large 4 1T (recomendado)'
            description = 'Modelo NVIDIA de raciocinio'
            provider = 'nvidia'
            apiFormat = 'openai'
            apiUrl = 'https://integrate.api.nvidia.com/v1'
            apiKey = $kNv
            externalModelName = 'mistralai/mistral-large-4-1t-a52b'
            enabled = $eNv
            timeout = 1800000
            contextWindow = 262144
            maxOutputTokens = 65536
            supportsVision = $false
            supportsThinking = $true
            encrypted = $false
        },
        [ordered]@{
            name = 'models/nemotron-3-ultra'
            displayName = 'Nemotron 3 Ultra 550B (1M de contexto)'
            description = 'Modelo NVIDIA de raciocinio pesado'
            provider = 'nvidia'
            apiFormat = 'openai'
            apiUrl = 'https://integrate.api.nvidia.com/v1'
            apiKey = $kNv
            externalModelName = 'nvidia/nemotron-3-ultra-550b-a55b'
            enabled = $eNv
            timeout = 1800000
            contextWindow = 1048576
            maxOutputTokens = 65536
            supportsVision = $false
            supportsThinking = $true
            encrypted = $false
        },
        [ordered]@{
            name = 'models/nemotron-3.5-lightning'
            displayName = 'Nemotron 3.5 Lightning 30B (veloz, 1M de contexto)'
            description = 'Modelo NVIDIA voltado a velocidade'
            provider = 'nvidia'
            apiFormat = 'openai'
            apiUrl = 'https://integrate.api.nvidia.com/v1'
            apiKey = $kNv
            externalModelName = 'nvidia/nemotron-3.5-lightning-30b-a3b'
            enabled = $eNv
            timeout = 1800000
            contextWindow = 1048576
            maxOutputTokens = 262144
            supportsVision = $false
            supportsThinking = $true
            encrypted = $false
        },
        [ordered]@{
            name = 'models/minimax-m3.1-flash'
            displayName = 'MiniMax M3.1 Flash (multimodal)'
            description = 'Modelo NVIDIA multimodal'
            provider = 'nvidia'
            apiFormat = 'openai'
            apiUrl = 'https://integrate.api.nvidia.com/v1'
            apiKey = $kNv
            externalModelName = 'minimaxai/minimax-m3.1-flash'
            enabled = $eNv
            timeout = 1800000
            contextWindow = 262144
            maxOutputTokens = 262143
            supportsVision = $true
            supportsThinking = $true
            encrypted = $false
        },
        [ordered]@{
            name = 'models/tokenrouter-deepseek-v4.1-flash-1214-free'
            displayName = 'TokenRouter gratuito | DeepSeek V4.1 Flash 1214'
            description = 'Modelo gratuito do TokenRouter'
            provider = 'custom'
            apiFormat = 'openai'
            apiUrl = 'https://api.tokenrouter.com/v1'
            apiKey = $kTr
            externalModelName = 'deepseek/deepseek-v4.1-flash-1214-free'
            enabled = $eTr
            timeout = 1800000
            contextWindow = 1048576
            maxOutputTokens = 65536
            supportsVision = $false
            supportsThinking = $true
            encrypted = $false
        }
    )
    $conteudo = ([ordered]@{ models = $modelos } | ConvertTo-Json -Depth 10) + "`n"
    Write-TextFileNoBom -Caminho $modelsFile -Texto $conteudo
    Write-Ok "custom_models.json gravado em $modelsFile"
    if (-not $nvidiaOk) { Write-Aviso 'Chave NVIDIA nao informada: modelos NVIDIA ficaram desabilitados. Use o gerenciador (start --open) ou -Force para cadastrar.' }
    if (-not $trOk) { Write-Aviso 'Chave TokenRouter nao informada: modelo TokenRouter ficou desabilitado. Use o gerenciador (start --open) ou -Force para cadastrar.' }
    Write-Info 'As chaves em texto puro serao criptografadas (local-gcm) na primeira subida do proxy.'
}

# Repara custom_model_identities.json (indice fora de 0..650 / duplicado / BOM)
if (Test-Path -LiteralPath $identFile) {
    $identTxt = Read-TextFileSemBom $identFile
    $precisaGravar = $false
    $identObj = $null
    try {
        $identObj = $identTxt | ConvertFrom-Json
    } catch {
        $bkp = Backup-Arquivo $identFile ((Get-Date -Format 'yyyyMMdd-HHmmss') + '-invalido')
        Write-Aviso "custom_model_identities.json ilegivel (JSON invalido). Backup em $bkp. Ele sera recriado pelo proxy."
        Remove-Item -LiteralPath $identFile -Force
        $identObj = $null
    }
    if ($null -ne $identObj) {
        $nomesInvalidos = @()
        $usados = @{}
        foreach ($prop in @($identObj.assignments.PSObject.Properties)) {
            $nome = $prop.Name
            $val = $prop.Value
            $num = 0
            $ehInt = [int]::TryParse([string]$val, [ref]$num)
            $invalido = (-not $ehInt) -or ($num -lt 0) -or ($num -ge 651) -or ($usados.ContainsKey($num))
            if ($invalido) {
                $nomesInvalidos += $nome
            } else {
                $usados[$num] = $nome
            }
        }
        if ($nomesInvalidos.Count -gt 0) {
            $bkp = Backup-Arquivo $identFile ((Get-Date -Format 'yyyyMMdd-HHmmss') + '-indices-invalidos')
            Write-Aviso "Identidades invalidas encontradas: $($nomesInvalidos -join ', '). Backup: $bkp"
            foreach ($n in $nomesInvalidos) {
                $identObj.assignments.PSObject.Properties.Remove($n)
            }
            $precisaGravar = $true
        }
        if ($precisaGravar) {
            $novo = $identObj | ConvertTo-Json -Depth 10
            Write-TextFileNoBom -Caminho $identFile -Texto ($novo + "`n")
            Write-Ok 'custom_model_identities.json reparado (indices invalidos removidos; o proxy realoca no proximo pedido).'
        }
    }
} else {
    Write-Info 'custom_model_identities.json ainda nao existe (o proxy cria ao iniciar).'
}

# ---------------------------------------------------------------------------
# 8) Subir o proxy
# ---------------------------------------------------------------------------
Write-Titulo '8/10 Subindo o proxy local'
if ($SkipService) {
    Write-Aviso '-SkipService usado: o proxy nao foi iniciado agora.'
} else {
    Push-Location $AddonPath
    try {
        & node 'scripts\desktop-service.mjs' start 2>&1 | Out-Host
        if ($LASTEXITCODE -ne 0) { Fail 'Nao foi possivel iniciar o proxy (desktop-service.mjs start).' }
        Write-Ok 'Proxy iniciado.'
    } finally { Pop-Location }
}

# ---------------------------------------------------------------------------
# 9) Auto-inicializacao com o Windows
# ---------------------------------------------------------------------------
Write-Titulo '9/10 Inicializacao automatica com o Windows'
if ($SkipStartup) {
    Write-Aviso '-SkipStartup usado: VBS de auto-inicializacao nao foi criado.'
} else {
    $startupDir = [Environment]::GetFolderPath('Startup')
    if (-not (Test-Path -LiteralPath $startupDir)) { New-Item -ItemType Directory -Path $startupDir -Force | Out-Null }
    $vbs = Join-Path $startupDir 'Antigravity_Proxy.vbs'
    $serviceScript = Join-Path $AddonPath 'scripts\desktop-service.mjs'
    $vbsTexto = "' Antigravity local proxy (127.0.0.1:50999) - inicia oculto junto com o Windows`r`n" +
        "Option Explicit`r`n" +
        "Dim sh`r`n" +
        "Set sh = CreateObject(`"WScript.Shell`")`r`n" +
        'sh.Run """' + $nodeExe + '"" ""' + $serviceScript + '"" start", 0, False' + "`r`n"
    Write-TextFileNoBom -Caminho $vbs -Texto $vbsTexto
    Write-Ok "VBS criado: $vbs"
}

if ($ComFabrica) {
    $fabrica = Join-Path $HOME 'Desktop\postagens\iniciar_fabrica.bat'
    if (Test-Path -LiteralPath $fabrica) {
        $regPath = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
        if (-not (Test-Path $regPath)) { New-Item -Path $regPath -Force | Out-Null }
        Set-ItemProperty -Path $regPath -Name 'FabricaPosts' -Value $fabrica
        Write-Ok "Fabrica de posts registrada para iniciar no logon: $fabrica"
    } else {
        Write-Aviso "-ComFabrica pedido, mas $fabrica nao existe."
    }
}

# ---------------------------------------------------------------------------
# 10) Validacao final
# ---------------------------------------------------------------------------
Write-Titulo '10/10 Validacao final'
Push-Location $AddonPath
try {
    Write-Host '--- doctor ---'
    & node 'scripts\doctor.mjs' --json 2>&1 | Out-Host

    Write-Host '--- ide status ---'
    & node 'scripts\ide.mjs' status 2>&1 | Out-Host

    Write-Host '--- proxy status ---'
    $st = & node 'scripts\desktop-service.mjs' status 2>&1 | Out-String
    Write-Host $st

    if ($st -match '"status":\s*"running"') {
        try {
            $r = Invoke-RestMethod -Uri 'http://127.0.0.1:50999/v1internal:fetchAvailableModels' `
                -Method Post -Body '{}' -ContentType 'application/json' -TimeoutSec 20
            $nomes = @($r.models.PSObject.Properties.Name | Where-Object { $_ -like 'custom-*' })
            Write-Host ("--- modelos servidos pelo proxy ({0}) ---" -f $nomes.Count)
            foreach ($n in $nomes) { Write-Host "  $n" }
            if ($nomes.Count -eq 0) {
                Write-Aviso 'O proxy nao listou modelos custom. Confira chaves/identidades e reinicie o servico.'
            } else {
                Write-Ok "Proxy respondendo com $($nomes.Count) modelo(s) custom."
            }
        } catch {
            Write-Aviso "Falha ao consultar fetchAvailableModels: $($_.Exception.Message)"
        }
    } else {
        Write-Aviso 'Proxy nao esta rodando.'
    }
} finally { Pop-Location }

Write-Host ''
Write-Host '============================================================' -ForegroundColor Green
Write-Host '  Instalacao concluida.' -ForegroundColor Green
Write-Host '============================================================' -ForegroundColor Green
Write-Host "  Complemento : $AddonPath"
Write-Host "  Dados       : $DataDir"
Write-Host "  Proxy       : http://127.0.0.1:50999"
Write-Host "  Startup VBS : $([Environment]::GetFolderPath('Startup'))\Antigravity_Proxy.vbs"
Write-Host ''
Write-Host '  Proximos passos:' -ForegroundColor Cyan
Write-Host '   1. Se o Antigravity IDE estava aberto, feche e reabra.'
Write-Host '   2. Escolha um modelo custom-* no seletor do chat e envie um prompt.'
Write-Host '   3. Teste manual (POST):'
Write-Host '      $r = Invoke-RestMethod -Uri "http://127.0.0.1:50999/v1internal:fetchAvailableModels" -Method Post -Body "{}" -ContentType "application/json"'
Write-Host '   4. Se o erro persistir, veja:'
Write-Host '      Get-Content "$env:USERPROFILE\.gemini\antigravity\.ide-proxy\service.log" -Tail 30'
Write-Host '   5. Para reverter: powershell -ExecutionPolicy Bypass -File .\INSTALAR_DO_ZERO.ps1 -Remover'
Write-Host ''
exit 0
