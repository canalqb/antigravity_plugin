# Funcoes auxiliares do instalador.
# Mantidas em arquivo separado para poderem ser testadas sem executar o instalador inteiro.
# Objetivo: encerrar processos do plugin (inclusive o servidor da interface, que pode
# estar com o diretorio de trabalho preso em <InstallDir>\src) e sincronizar os arquivos
# de forma segura, sem aninhar src\src e sem apagar a instalacao quando a pasta esta em uso.

function Get-PluginProcessIds {
    param([int[]]$ExcludeProcessIds = @())
    $ids = New-Object System.Collections.Generic.List[int]
    try {
        $procs = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue
    } catch {
        $procs = @()
    }
    foreach ($p in $procs) {
        $procId = [int]$p.ProcessId
        if ($procId -eq $PID) { continue }
        if ($ExcludeProcessIds -contains $procId) { continue }
        $cmd = [string]$p.CommandLine
        if (-not $cmd) { continue }
        $isPlugin = ($cmd -match '(^|\s)-m\s+antigravity_plugin(\s|$)') -or ($cmd -match 'antigravity_tray\.ps1')
        if ($isPlugin) { $ids.Add($procId) }
    }
    return @($ids | Select-Object -Unique)
}

function Stop-PluginProcesses {
    param(
        [int[]]$ExcludeProcessIds = @(),
        [int]$TimeoutSeconds = 10
    )
    $targets = @(Get-PluginProcessIds -ExcludeProcessIds $ExcludeProcessIds)
    foreach ($procId in $targets) {
        try { Stop-Process -Id $procId -Force -ErrorAction Stop } catch { }
    }
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    $remaining = @($targets | Where-Object { Get-Process -Id $_ -ErrorAction SilentlyContinue })
    while ($remaining.Count -gt 0 -and (Get-Date) -lt $deadline) {
        Start-Sleep -Milliseconds 200
        $remaining = @($targets | Where-Object { Get-Process -Id $_ -ErrorAction SilentlyContinue })
    }
    if ($remaining.Count -gt 0) {
        foreach ($procId in $remaining) {
            try { & taskkill.exe /F /PID $procId 2>$null | Out-Null } catch { }
        }
        Start-Sleep -Milliseconds 500
        $remaining = @($targets | Where-Object { Get-Process -Id $_ -ErrorAction SilentlyContinue })
    }
    if ($remaining.Count -gt 0) {
        throw ("Nao foi possivel encerrar processo(s) do plugin: " + ($remaining -join ', ') + ". Feche o aplicativo e tente novamente.")
    }
    if ($targets.Count -gt 0) {
        Start-Sleep -Milliseconds 250
    }
    return @()
}

function Sync-PluginDirectories {
    param(
        [Parameter(Mandatory = $true)][string]$RepoRoot,
        [Parameter(Mandatory = $true)][string]$InstallDir
    )
    $dirs = @('src', 'tray', 'assets', 'install')
    $files = @('VERSION', 'README.md', 'LEIA-ME.txt', 'CHANGELOG.md', 'LICENSE')
    $validation = Join-Path 'src' 'antigravity_plugin\__main__.py'
    if (-not (Test-Path -LiteralPath (Join-Path $RepoRoot $validation))) {
        throw "Repositorio incompleto: $validation ausente em $RepoRoot"
    }
    if (-not (Test-Path -LiteralPath $InstallDir)) {
        New-Item -ItemType Directory -Path $InstallDir -Force | Out-Null
    }
    $tag = [Guid]::NewGuid().ToString('N').Substring(0, 8)
    $stage = Join-Path $InstallDir ('.sync-new-' + $tag)
    $backup = Join-Path $InstallDir ('.sync-old-' + $tag)
    New-Item -ItemType Directory -Path $stage -Force | Out-Null
    New-Item -ItemType Directory -Path $backup -Force | Out-Null
    try {
        foreach ($name in $dirs) {
            $src = Join-Path $RepoRoot $name
            if (-not (Test-Path -LiteralPath $src)) { continue }
            $dest = Join-Path $stage $name
            Copy-Item -LiteralPath $src -Destination $dest -Recurse -Force
            Get-ChildItem -LiteralPath $dest -Recurse -Directory -Filter '__pycache__' -ErrorAction SilentlyContinue |
                Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
        }
        foreach ($name in $files) {
            $src = Join-Path $RepoRoot $name
            if (Test-Path -LiteralPath $src) {
                Copy-Item -LiteralPath $src -Destination (Join-Path $stage $name) -Force
            }
        }
        if (-not (Test-Path -LiteralPath (Join-Path $stage $validation))) {
            throw "Copia incompleta: $validation nao foi gerado em $stage"
        }
        $moved = @()
        $replaced = @()
        try {
            foreach ($name in $dirs) {
                $srcStage = Join-Path $stage $name
                if (-not (Test-Path -LiteralPath $srcStage)) { continue }
                $dest = Join-Path $InstallDir $name
                if (Test-Path -LiteralPath $dest) {
                    $old = Join-Path $backup $name
                    try {
                        Move-Item -LiteralPath $dest -Destination $old -Force -ErrorAction Stop
                    } catch {
                        throw ("Nao foi possivel substituir $dest (processo do plugin em uso ou arquivo bloqueado). Encerre o plugin e tente novamente. Detalhe: " + $_.Exception.Message)
                    }
                    $moved += $name
                }
                Move-Item -LiteralPath $srcStage -Destination $dest -Force -ErrorAction Stop
                $replaced += $name
            }
            foreach ($name in $files) {
                $srcStage = Join-Path $stage $name
                if (-not (Test-Path -LiteralPath $srcStage)) { continue }
                $dest = Join-Path $InstallDir $name
                Copy-Item -LiteralPath $srcStage -Destination $dest -Force
            }
        } catch {
            # restaura o que ja tinha sido substituido antes de propagar o erro
            foreach ($name in $replaced) {
                $dest = Join-Path $InstallDir $name
                $srcStage = Join-Path $stage $name
                if ((-not (Test-Path -LiteralPath $srcStage)) -and (Test-Path -LiteralPath $dest)) {
                    try { Move-Item -LiteralPath $dest -Destination $srcStage -Force -ErrorAction Stop } catch { }
                }
            }
            foreach ($name in $moved) {
                $old = Join-Path $backup $name
                $dest = Join-Path $InstallDir $name
                if ((-not (Test-Path -LiteralPath $dest)) -and (Test-Path -LiteralPath $old)) {
                    try { Move-Item -LiteralPath $old -Destination $dest -Force -ErrorAction Stop } catch { }
                }
            }
            throw
        }
        # remove pasta aninhada deixada por instalacoes antigas (src\src)
        $nested = Join-Path $InstallDir 'src\src'
        if (Test-Path -LiteralPath $nested) {
            try {
                Remove-Item -LiteralPath $nested -Recurse -Force -ErrorAction Stop
            } catch {
                throw "Pasta aninhada src\src nao pode ser removida: $($_.Exception.Message)"
            }
        }
        if (-not (Test-Path -LiteralPath (Join-Path $InstallDir $validation))) {
            throw "Instalacao invalida: $validation ausente em $InstallDir"
        }
    } finally {
        if (Test-Path -LiteralPath $stage) { Remove-Item -LiteralPath $stage -Recurse -Force -ErrorAction SilentlyContinue }
        if (Test-Path -LiteralPath $backup) { Remove-Item -LiteralPath $backup -Recurse -Force -ErrorAction SilentlyContinue }
    }
}
