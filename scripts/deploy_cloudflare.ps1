#Requires -Version 5.1
<#
.SYNOPSIS
    Publica a pasta site/ no Cloudflare Pages (projeto antigravity-plugin-canalqb).
.DESCRIPTION
    Requer as variaveis de ambiente:
      CLOUDFLARE_API_TOKEN  (token com permissao Cloudflare Pages: Edit)
      CLOUDFLARE_ACCOUNT_ID (ID da conta)
    Uso:
      $env:CLOUDFLARE_API_TOKEN="..." ; $env:CLOUDFLARE_ACCOUNT_ID="..."
      powershell -ExecutionPolicy Bypass -File .\scripts\deploy_cloudflare.ps1
    O dominio personalizado antigravity.canalqb.com.br deve ser adicionado no painel
    Cloudflare Pages > projeto > Custom domains (ou via API).
#>
param(
    [string]$ProjectName = 'antigravity-plugin-canalqb',
    [string]$Branch = 'main'
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
if (-not $env:CLOUDFLARE_API_TOKEN -or -not $env:CLOUDFLARE_ACCOUNT_ID) {
    Write-Host 'Defina CLOUDFLARE_API_TOKEN e CLOUDFLARE_ACCOUNT_ID no ambiente.' -ForegroundColor Yellow
    exit 2
}
& python (Join-Path $root 'scripts\build_site.py')
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
Push-Location $root
try {
    $cmd = 'npx --yes wrangler@latest pages deploy site --project-name=' + $ProjectName + ' --branch=' + $Branch + ' --commit-dirty=true'
    cmd /c $cmd
    exit $LASTEXITCODE
} finally { Pop-Location }
