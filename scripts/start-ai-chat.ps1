<#
.SYNOPSIS
    Starts LM Studio's local API server, loads gemma-3-4b-it-abliterated, and starts the FastAPI OpenEMR AI Chat service.
#>

[CmdletBinding()]
param(
    [string]$Model = "gemma-3-4b-it-abliterated",
    [int]$LmStudioPort = 1234,
    [int]$FastApiPort = 8090,
    [int]$ContextLength = 8192,
    [string]$Gpu = "max",
    [switch]$Reload,
    [switch]$OpenBrowser
)

$ErrorActionPreference = "Stop"

$ProjectRoot = Split-Path -Parent $PSScriptRoot
$ServiceDir = Join-Path $ProjectRoot "src\cds-service"
$UvicornExe = Join-Path $ProjectRoot "src\.venv\Scripts\uvicorn.exe"

if (-not (Test-Path $UvicornExe)) {
    throw "uvicorn.exe not found at '$UvicornExe'."
}

function Resolve-LmsPath {
    $Cmd = Get-Command lms.exe -ErrorAction SilentlyContinue
    if ($Cmd) {
        return $Cmd.Source
    }
    $DefaultUserBin = Join-Path $env:USERPROFILE ".lmstudio\bin\lms.exe"
    if (Test-Path $DefaultUserBin) {
        return $DefaultUserBin
    }
    throw "LM Studio CLI (lms.exe) not found in PATH or '$DefaultUserBin'. Open LM Studio -> Developer/CLI or run 'lms bootstrap' once."
}

function Get-LoadedLmModels {
    param([int]$Port)
    try {
        $Resp = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/v1/models" -Method Get -TimeoutSec 2
        if ($Resp -and $Resp.data) {
            return @($Resp.data | ForEach-Object { $_.id })
        }
        return @()
    }
    catch {
        return $null
    }
}

$LmsExe = Resolve-LmsPath
Write-Host "Using LM Studio CLI: $LmsExe" -ForegroundColor Cyan

# 1. Ensure LM Studio local server is running
$LoadedModels = Get-LoadedLmModels -Port $LmStudioPort
if ($null -eq $LoadedModels) {
    Write-Host "Starting LM Studio server on port $LmStudioPort..." -ForegroundColor Yellow
    & $LmsExe server start --port $LmStudioPort --cors
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to start LM Studio server (exit code $LASTEXITCODE)."
    }

    $Deadline = (Get-Date).AddSeconds(20)
    while ((Get-Date) -lt $Deadline) {
        $LoadedModels = Get-LoadedLmModels -Port $LmStudioPort
        if ($null -ne $LoadedModels) {
            break
        }
        Start-Sleep -Seconds 1
    }
    if ($null -eq $LoadedModels) {
        throw "LM Studio server did not respond on http://127.0.0.1:$LmStudioPort/v1/models."
    }
}
else {
    Write-Host "LM Studio server is already running on port $LmStudioPort." -ForegroundColor Green
}

# 2. Load the requested LLM if not already loaded
$AlreadyLoaded = $LoadedModels | Where-Object { $_ -eq $Model -or $_ -like "*$Model*" }
if ($AlreadyLoaded) {
    Write-Host "Model '$Model' is already loaded ($($AlreadyLoaded -join ', '))." -ForegroundColor Green
}
else {
    Write-Host "Loading model '$Model' in LM Studio..." -ForegroundColor Yellow
    & $LmsExe load $Model --identifier $Model --gpu $Gpu --context-length $ContextLength --yes
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to load model '$Model' via lms (exit code $LASTEXITCODE). Verify the model is downloaded in LM Studio ('lms ls')."
    }
    Write-Host "Model '$Model' loaded." -ForegroundColor Green
}

# 3. Start FastAPI service
$env:LLM_MODEL = $Model
$env:LLM_BASE_URL = "http://localhost:$LmStudioPort/v1"

$ChatUrl = "http://localhost:$FastApiPort/"
Write-Host "Starting OpenEMR AI Chat FastAPI server at $ChatUrl ..." -ForegroundColor Cyan
if ($OpenBrowser) {
    Start-Process $ChatUrl
}

Push-Location $ServiceDir
try {
    $UvicornArgs = @("main:create_app", "--factory", "--host", "127.0.0.1", "--port", "$FastApiPort")
    if ($Reload) {
        $UvicornArgs += "--reload"
    }
    & $UvicornExe @UvicornArgs
}
finally {
    Pop-Location
}
