<#
.SYNOPSIS
    One-click desktop launcher for ForkManta (SDK + FastAPI Backend + Desktop Workbench).
.EXAMPLE
    .\start-forkmanta.ps1
    .\start-forkmanta.ps1 -Port 8765 -NoBrowser
#>
param(
    [string]$BindHost = "127.0.0.1",
    [int]$Port = 8765,
    [string]$RunsDir = "",
    [string]$LabRoot = "",
    [switch]$NoBrowser,
    [switch]$RebuildFrontend
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

$ForkMantaExe = Join-Path $Root ".venv\Scripts\forkmanta.exe"
$VenvPy = Join-Path $Root ".venv\Scripts\python.exe"
$FrontendDir = Join-Path $Root "frontend"
$DistIndex = Join-Path $Root "src\forkmanta\static_ui\index.html"

Write-Host ""
Write-Host "==================================================" -ForegroundColor Cyan
Write-Host "  ForkManta v1.0.0 Copy-Safety & Sandbox Studio   " -ForegroundColor Cyan
Write-Host "==================================================" -ForegroundColor Cyan

if (-not (Test-Path $ForkMantaExe)) {
    Write-Host "[1/3] Creating Python virtual environment and installing ForkManta SDK..." -ForegroundColor Yellow
    if (Get-Command uv -ErrorAction SilentlyContinue) {
        & uv venv (Join-Path $Root ".venv")
        & uv pip install --python $VenvPy -e $Root
    } else {
        & python -m venv (Join-Path $Root ".venv")
        & $VenvPy -m pip install -e $Root
    }
}

if ($RebuildFrontend -or -not (Test-Path $DistIndex)) {
    Write-Host "[2/3] Building desktop frontend bundle (React + Vite)..." -ForegroundColor Yellow
    Push-Location $FrontendDir
    try {
        if (-not (Test-Path (Join-Path $FrontendDir "node_modules"))) {
            & npm.cmd ci
        }
        & npm.cmd run build
    } finally {
        Pop-Location
    }
    $SyncScript = Join-Path $Root "scripts\sync_package_assets.py"
    if (Test-Path $SyncScript) {
        & $VenvPy $SyncScript
    }
}

$url = "http://${BindHost}:${Port}"
$argsList = @("serve", "--host", $BindHost, "--port", "$Port")
if ($RunsDir) { $argsList += @("--runs-dir", $RunsDir) }
if ($LabRoot) { $argsList += @("--lab-root", $LabRoot) }

Write-Host "[3/3] Starting ForkManta Server at $url ..." -ForegroundColor Green
Write-Host "      Safety mode: read-only n8n & local draft resolutions (production DB write-back disabled)." -ForegroundColor DarkGray
Write-Host "      Press Ctrl+C in this window to stop the server." -ForegroundColor DarkGray
Write-Host ""

if (-not $NoBrowser) {
    Start-Job -ScriptBlock {
        param($TargetUrl)
        for ($i = 0; $i -lt 30; $i++) {
            try {
                $r = Invoke-WebRequest -UseBasicParsing -Uri "$TargetUrl/api/health" -TimeoutSec 2
                if ($r.StatusCode -eq 200) {
                    Start-Process $TargetUrl
                    break
                }
            } catch {
                Start-Sleep -Milliseconds 400
            }
        }
    } -ArgumentList $url | Out-Null
}

& $ForkMantaExe @argsList
