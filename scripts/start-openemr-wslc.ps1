<#
.SYNOPSIS
    Starts MariaDB and OpenEMR containers using wslc (designed for Windows Task Scheduler at startup/logon).
#>

[CmdletBinding()]
param(
    [int]$MaxWslWaitSeconds = 60
)

$ErrorActionPreference = "Stop"

$ProjectRoot = Split-Path -Parent $PSScriptRoot
$LogDir = Join-Path $ProjectRoot "logs"
$LogFile = Join-Path $LogDir "openemr-wslc-startup.log"
New-Item -ItemType Directory -Path $LogDir -Force | Out-Null

function Write-Log {
    param([string]$Message)
    $Line = "[{0}] {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $Message
    Write-Output $Line
    Add-Content -Path $LogFile -Value $Line -Encoding UTF8
}

function Resolve-WslcPath {
    $DefaultPath = "C:\Program Files\WSL\wslc.exe"
    if (Test-Path $DefaultPath) {
        return $DefaultPath
    }
    $Cmd = Get-Command wslc.exe -ErrorAction SilentlyContinue
    if ($Cmd) {
        return $Cmd.Source
    }
    throw "wslc.exe was not found in 'C:\Program Files\WSL\wslc.exe' or PATH."
}

function Invoke-Wslc {
    param([string[]]$Arguments)
    $Output = & $script:WslcExe @Arguments 2>&1
    return [PSCustomObject]@{
        ExitCode = $LASTEXITCODE
        Output   = ($Output | Out-String).Trim()
    }
}

function Ensure-Network {
    param([string]$Name)
    $Check = Invoke-Wslc -Arguments @("network", "inspect", $Name)
    if ($Check.ExitCode -eq 0) {
        Write-Log "Network '$Name' already exists."
        return
    }
    Write-Log "Creating wslc network '$Name'..."
    $Create = Invoke-Wslc -Arguments @("network", "create", $Name)
    if ($Create.ExitCode -ne 0) {
        throw "Failed to create network '$Name': $($Create.Output)"
    }
}

function Ensure-VhdVolume {
    param(
        [string]$Name,
        [string]$SizeBytes = "2000000000"
    )
    $Check = Invoke-Wslc -Arguments @("volume", "inspect", $Name)
    if ($Check.ExitCode -eq 0) {
        Write-Log "Volume '$Name' already exists."
        return
    }
    Write-Log "Creating VHD volume '$Name' ($SizeBytes bytes)..."
    $Create = Invoke-Wslc -Arguments @("volume", "create", "--driver", "vhd", "-o", "SizeBytes=$SizeBytes", $Name)
    if ($Create.ExitCode -ne 0) {
        throw "Failed to create volume '$Name': $($Create.Output)"
    }
}

function Get-ContainerState {
    param([string]$Name)
    $Inspect = Invoke-Wslc -Arguments @("container", "inspect", $Name)
    if ($Inspect.ExitCode -ne 0 -or [string]::IsNullOrWhiteSpace($Inspect.Output)) {
        return "missing"
    }
    try {
        $Parsed = $Inspect.Output | ConvertFrom-Json
        if ($Parsed -is [System.Array] -and $Parsed.Count -gt 0) {
            $Parsed = $Parsed[0]
        }
        if ($Parsed.State -and $Parsed.State.Running -eq $true) {
            return "running"
        }
        if ($Parsed.State -and $Parsed.State.Status -eq "running") {
            return "running"
        }
        return "stopped"
    }
    catch {
        # Fallback to wslc list if inspect output format differs
        $RunningList = Invoke-Wslc -Arguments @("list", "--quiet", "--filter", "name=^$Name$")
        if ($RunningList.ExitCode -eq 0 -and -not [string]::IsNullOrWhiteSpace($RunningList.Output)) {
            return "running"
        }
        return "stopped"
    }
}

function Ensure-ContainerRunning {
    param(
        [string]$Name,
        [string[]]$RunArgs
    )
    $State = Get-ContainerState -Name $Name
    switch ($State) {
        "running" {
            Write-Log "Container '$Name' is already running."
            return $false
        }
        "stopped" {
            Write-Log "Starting existing container '$Name'..."
            $Start = Invoke-Wslc -Arguments @("container", "start", $Name)
            if ($Start.ExitCode -ne 0) {
                throw "Failed to start container '$Name': $($Start.Output)"
            }
            Write-Log "Container '$Name' started."
            return $true
        }
        default {
            Write-Log "Creating and starting container '$Name'..."
            $Run = Invoke-Wslc -Arguments (@("run") + $RunArgs)
            if ($Run.ExitCode -ne 0) {
                throw "Failed to run container '$Name': $($Run.Output)"
            }
            Write-Log "Container '$Name' created and started."
            return $true
        }
    }
}

try {
    Write-Log "=== OpenEMR wslc startup initiated ==="
    $script:WslcExe = Resolve-WslcPath
    Write-Log "Using wslc at '$script:WslcExe'."

    # Wait for WSL/wslc daemon readiness (important right after Windows boot)
    $Deadline = (Get-Date).AddSeconds($MaxWslWaitSeconds)
    $Ready = $false
    while ((Get-Date) -lt $Deadline) {
        $Probe = Invoke-Wslc -Arguments @("info")
        if ($Probe.ExitCode -eq 0) {
            $Ready = $true
            break
        }
        Write-Log "Waiting for wslc to become ready..."
        Start-Sleep -Seconds 5
    }
    if (-not $Ready) {
        throw "wslc did not become ready within $MaxWslWaitSeconds seconds."
    }

    Ensure-Network -Name "openemr-net"
    Ensure-VhdVolume -Name "openemr-db"
    Ensure-VhdVolume -Name "openemr-sites"

    $DbStarted = Ensure-ContainerRunning -Name "openemr-mysql" -RunArgs @(
        "-d",
        "--name", "openemr-mysql",
        "--network", "openemr-net",
        "-v", "openemr-db:/var/lib/mysql",
        "-e", "MYSQL_ROOT_PASSWORD=root",
        "mariadb:11.4",
        "--character-set-server=utf8mb4"
    )

    if ($DbStarted) {
        Write-Log "Waiting 5 seconds for MariaDB initialization..."
        Start-Sleep -Seconds 5
    }

    Ensure-ContainerRunning -Name "openemr-app" -RunArgs @(
        "-d",
        "--name", "openemr-app",
        "--network", "openemr-net",
        "-p", "8080:80",
        "-p", "8443:443",
        "-v", "openemr-sites:/var/www/localhost/htdocs/openemr/sites",
        "-e", "MYSQL_HOST=openemr-mysql",
        "-e", "MYSQL_ROOT_PASS=root",
        "-e", "OE_USER=admin",
        "-e", "OE_PASS=pass",
        "openemr/openemr:latest"
    ) | Out-Null

    Write-Log "OpenEMR startup complete. Web UI: https://localhost:8443"
    exit 0
}
catch {
    Write-Log "ERROR: $($_.Exception.Message)"
    exit 1
}
