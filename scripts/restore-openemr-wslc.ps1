<#
.SYNOPSIS
    Restores OpenEMR MariaDB (openemr-db) and sites files (openemr-sites) from a wslc backup folder.
.DESCRIPTION
    Supports restoring both database and sites (or selectively via -SkipDb / -SkipSites).
    Pass -BackupDir "latest" to restore the most recent backup under -BackupRoot.
#>

[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$BackupDir,
    [string]$BackupRoot = "C:\openemr-backups",
    [string]$DbContainer = "openemr-mysql",
    [string]$AppContainer = "openemr-app",
    [string]$DbRootUser = "root",
    [string]$DbRootPassword = "root",
    [string]$SitesVolume = "openemr-sites",
    [switch]$SkipDb,
    [switch]$SkipSites,
    [switch]$Force
)

$ErrorActionPreference = "Stop"

$ProjectRoot = Split-Path -Parent $PSScriptRoot
$LogDir = Join-Path $ProjectRoot "logs"
$LogFile = Join-Path $LogDir "openemr-wslc-restore.log"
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
        if ($Parsed.State -and ($Parsed.State.Running -eq $true -or $Parsed.State.Status -eq "running")) {
            return "running"
        }
        return "stopped"
    }
    catch {
        return "unknown"
    }
}

function Verify-BackupHashes {
    param(
        [string]$Dir,
        [string]$ManifestPath,
        [bool]$CheckDb,
        [bool]$CheckSites
    )
    if (-not (Test-Path $ManifestPath)) {
        Write-Log "manifest.txt not found; skipping SHA-256 verification."
        return
    }
    $Manifest = @{}
    foreach ($Line in Get-Content -Path $ManifestPath -Encoding UTF8) {
        if ($Line -match '^([^=]+)=(.*)$') {
            $Manifest[$Matches[1].Trim()] = $Matches[2].Trim()
        }
    }
    if ($CheckDb -and $Manifest.ContainsKey("openemr-db.sql.gz.sha256")) {
        $Actual = (Get-FileHash -Path (Join-Path $Dir "openemr-db.sql.gz") -Algorithm SHA256).Hash
        if ($Actual -ne $Manifest["openemr-db.sql.gz.sha256"]) {
            throw "SHA-256 mismatch on openemr-db.sql.gz! Backup may be corrupted."
        }
        Write-Log "Verified openemr-db.sql.gz SHA-256."
    }
    if ($CheckSites -and $Manifest.ContainsKey("openemr-sites.tar.gz.sha256")) {
        $Actual = (Get-FileHash -Path (Join-Path $Dir "openemr-sites.tar.gz") -Algorithm SHA256).Hash
        if ($Actual -ne $Manifest["openemr-sites.tar.gz.sha256"]) {
            throw "SHA-256 mismatch on openemr-sites.tar.gz! Backup may be corrupted."
        }
        Write-Log "Verified openemr-sites.tar.gz SHA-256."
    }
}

$AppWasStopped = $false

try {
    if ($SkipDb -and $SkipSites) {
        throw "Nothing to restore: both -SkipDb and -SkipSites were specified."
    }

    if ($BackupDir -eq "latest") {
        if (-not (Test-Path $BackupRoot)) {
            throw "BackupRoot '$BackupRoot' does not exist."
        }
        $Latest = Get-ChildItem -Path $BackupRoot -Directory |
            Where-Object { $_.Name -match '^\d{8}-\d{6}$' } |
            Sort-Object Name -Descending |
            Select-Object -First 1
        if (-not $Latest) {
            throw "No timestamped backup folders found in '$BackupRoot'."
        }
        $ResolvedBackupDir = $Latest.FullName
    }
    else {
        $ResolvedBackupDir = (Resolve-Path -Path $BackupDir).Path
    }

    $DbArchive = Join-Path $ResolvedBackupDir "openemr-db.sql.gz"
    $SitesArchive = Join-Path $ResolvedBackupDir "openemr-sites.tar.gz"
    $ManifestPath = Join-Path $ResolvedBackupDir "manifest.txt"

    if (-not $SkipDb -and -not (Test-Path $DbArchive)) {
        throw "Missing database backup file '$DbArchive'."
    }
    if (-not $SkipSites -and -not (Test-Path $SitesArchive)) {
        throw "Missing sites backup file '$SitesArchive'."
    }

    Write-Log "=== OpenEMR wslc restore prepared from '$ResolvedBackupDir' ==="
    Verify-BackupHashes -Dir $ResolvedBackupDir -ManifestPath $ManifestPath -CheckDb (-not $SkipDb) -CheckSites (-not $SkipSites)

    if (-not $Force) {
        Write-Warning "This will OVERWRITE OpenEMR data (DB=$(-not $SkipDb), Sites=$(-not $SkipSites)) from '$ResolvedBackupDir'."
        $Confirm = Read-Host "Type RESTORE to continue"
        if ($Confirm -ne "RESTORE") {
            Write-Log "Restore aborted by user."
            exit 1
        }
    }

    $script:WslcExe = Resolve-WslcPath

    # Stop OpenEMR app container during restore to avoid mid-restore writes
    $AppState = Get-ContainerState -Name $AppContainer
    if ($AppState -eq "running") {
        Write-Log "Stopping '$AppContainer' before restore..."
        $StopRes = Invoke-Wslc -Arguments @("container", "stop", $AppContainer)
        if ($StopRes.ExitCode -ne 0) {
            throw "Failed to stop '$AppContainer': $($StopRes.Output)"
        }
        $AppWasStopped = $true
    }

    # 1. Restore MariaDB
    if (-not $SkipDb) {
        $DbState = Get-ContainerState -Name $DbContainer
        if ($DbState -eq "missing") {
            throw "Database container '$DbContainer' does not exist. Run scripts\start-openemr-wslc.ps1 first to initialize containers/volumes."
        }
        if ($DbState -ne "running") {
            Write-Log "Starting '$DbContainer'..."
            $StartDb = Invoke-Wslc -Arguments @("container", "start", $DbContainer)
            if ($StartDb.ExitCode -ne 0) {
                throw "Failed to start '$DbContainer': $($StartDb.Output)"
            }
        }

        Write-Log "Waiting for MariaDB readiness in '$DbContainer'..."
        $DbReady = $false
        for ($i = 0; $i -lt 15; $i++) {
            $Ping = Invoke-Wslc -Arguments @("exec", "-e", "MYSQL_PWD=$DbRootPassword", $DbContainer, "sh", "-c", "DB_BIN=`$(command -v mariadb || command -v mysql) && `$DB_BIN -u'$DbRootUser' -e 'SELECT 1' >/dev/null 2>&1")
            if ($Ping.ExitCode -eq 0) {
                $DbReady = $true
                break
            }
            Start-Sleep -Seconds 2
        }
        if (-not $DbReady) {
            throw "MariaDB inside '$DbContainer' did not become ready within 30 seconds."
        }

        $ContainerRestoreTmp = "/tmp/restore-openemr-db.sql.gz"
        Write-Log "Copying and restoring database from '$DbArchive'..."
        try {
            $CpRes = Invoke-Wslc -Arguments @("cp", $DbArchive, "${DbContainer}:$ContainerRestoreTmp")
            if ($CpRes.ExitCode -ne 0) {
                throw "Failed to copy '$DbArchive' into '$DbContainer': $($CpRes.Output)"
            }
            $RestoreCmd = "DB_BIN=`$(command -v mariadb || command -v mysql) && gunzip -c '$ContainerRestoreTmp' | `$DB_BIN -u'$DbRootUser'"
            $ExecRes = Invoke-Wslc -Arguments @("exec", "-e", "MYSQL_PWD=$DbRootPassword", $DbContainer, "sh", "-c", $RestoreCmd)
            if ($ExecRes.ExitCode -ne 0) {
                throw "Database restore failed: $($ExecRes.Output)"
            }
        }
        finally {
            Invoke-Wslc -Arguments @("exec", $DbContainer, "rm", "-f", $ContainerRestoreTmp) | Out-Null
        }
        Write-Log "Database restore completed."
    }

    # 2. Restore OpenEMR sites named volume
    if (-not $SkipSites) {
        $VolCheck = Invoke-Wslc -Arguments @("volume", "inspect", $SitesVolume)
        if ($VolCheck.ExitCode -ne 0) {
            Write-Log "Volume '$SitesVolume' not found; creating VHD volume..."
            $VolCreate = Invoke-Wslc -Arguments @("volume", "create", "--driver", "vhd", "-o", "SizeBytes=2000000000", $SitesVolume)
            if ($VolCreate.ExitCode -ne 0) {
                throw "Failed to create volume '$SitesVolume': $($VolCreate.Output)"
            }
        }

        Write-Log "Restoring '$SitesVolume' from '$SitesArchive' via temporary alpine container..."
        $RestoreSitesCmd = "find /data -mindepth 1 -maxdepth 1 -exec rm -rf {} + && tar -xzf /backup/openemr-sites.tar.gz -C /data"
        $VolRestoreRes = Invoke-Wslc -Arguments @(
            "run", "--rm",
            "-v", "${SitesVolume}:/data",
            "-v", "${ResolvedBackupDir}:/backup",
            "alpine",
            "sh", "-c", $RestoreSitesCmd
        )
        if ($VolRestoreRes.ExitCode -ne 0) {
            throw "Sites restore failed: $($VolRestoreRes.Output)"
        }
        Write-Log "Sites volume restore completed."
    }

    # 3. Restart OpenEMR app container if it exists
    $PostAppState = Get-ContainerState -Name $AppContainer
    if ($PostAppState -eq "stopped") {
        Write-Log "Starting '$AppContainer'..."
        $StartApp = Invoke-Wslc -Arguments @("container", "start", $AppContainer)
        if ($StartApp.ExitCode -ne 0) {
            throw "Failed to start '$AppContainer': $($StartApp.Output)"
        }
        $AppWasStopped = $false
    }
    elseif ($PostAppState -eq "missing") {
        Write-Log "NOTE: '$AppContainer' does not exist yet. Run scripts\start-openemr-wslc.ps1 to create and start it."
    }

    Write-Log "=== OpenEMR wslc restore completed successfully ==="
    exit 0
}
catch {
    Write-Log "ERROR: $($_.Exception.Message)"
    exit 1
}
finally {
    if ($AppWasStopped) {
        $CurState = Get-ContainerState -Name $AppContainer
        if ($CurState -eq "stopped") {
            Write-Log "Attempting to restart '$AppContainer' after failure..."
            Invoke-Wslc -Arguments @("container", "start", $AppContainer) | Out-Null
        }
    }
}
