<#
.SYNOPSIS
    Backs up OpenEMR MariaDB (openemr-db) and sites files (openemr-sites) from wslc named volumes.
.DESCRIPTION
    Mirrors OpenEMR's openemr-docker-backup.sh workflow natively for Windows + wslc:
      1. Logical SQL dump (openemr-db.sql.gz) via mariadb-dump --single-transaction
      2. Compressed sites archive (openemr-sites.tar.gz) preserving Linux permissions/symlinks
      3. Manifest with container image info and SHA-256 checksums (manifest.txt)
      4. Optional retention pruning of backups older than -KeepDays
#>

[CmdletBinding()]
param(
    [string]$BackupRoot = "C:\openemr-backups",
    [string]$DbContainer = "openemr-mysql",
    [string]$AppContainer = "openemr-app",
    [string]$DbRootUser = "root",
    [string]$DbRootPassword = "root",
    [string]$SitesVolume = "openemr-sites",
    [int]$KeepDays = 14,
    [switch]$QuiesceApp
)

$ErrorActionPreference = "Stop"

$ProjectRoot = Split-Path -Parent $PSScriptRoot
$LogDir = Join-Path $ProjectRoot "logs"
$LogFile = Join-Path $LogDir "openemr-wslc-backup.log"
New-Item -ItemType Directory -Path $LogDir -Force | Out-Null
New-Item -ItemType Directory -Path $BackupRoot -Force | Out-Null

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

function Get-ContainerInfo {
    param([string]$Name)
    $Inspect = Invoke-Wslc -Arguments @("container", "inspect", $Name)
    if ($Inspect.ExitCode -ne 0 -or [string]::IsNullOrWhiteSpace($Inspect.Output)) {
        return [PSCustomObject]@{ State = "missing"; Image = "unknown" }
    }
    try {
        $Parsed = $Inspect.Output | ConvertFrom-Json
        if ($Parsed -is [System.Array] -and $Parsed.Count -gt 0) {
            $Parsed = $Parsed[0]
        }
        $Running = ($Parsed.State -and ($Parsed.State.Running -eq $true -or $Parsed.State.Status -eq "running"))
        $Image = if ($Parsed.Config -and $Parsed.Config.Image) { $Parsed.Config.Image } else { "unknown" }
        return [PSCustomObject]@{
            State = if ($Running) { "running" } else { "stopped" }
            Image = $Image
        }
    }
    catch {
        return [PSCustomObject]@{ State = "unknown"; Image = "unknown" }
    }
}

$Timestamp = Get-Date -Format "yyyyMMdd-HHmmss"
$StagingDir = Join-Path $BackupRoot ".in-progress-$Timestamp"
$FinalDir = Join-Path $BackupRoot $Timestamp
$AppWasRunning = $false
$AppStoppedByScript = $false

try {
    Write-Log "=== OpenEMR wslc backup started ($Timestamp) ==="
    $script:WslcExe = Resolve-WslcPath

    $DbInfo = Get-ContainerInfo -Name $DbContainer
    if ($DbInfo.State -ne "running") {
        throw "Database container '$DbContainer' is '$($DbInfo.State)'. Start it first (e.g. scripts\start-openemr-wslc.ps1)."
    }

    $AppInfo = Get-ContainerInfo -Name $AppContainer
    $AppWasRunning = ($AppInfo.State -eq "running")

    New-Item -ItemType Directory -Path $StagingDir -Force | Out-Null

    if ($QuiesceApp -and $AppWasRunning) {
        Write-Log "Stopping '$AppContainer' temporarily for point-in-time consistency..."
        $StopRes = Invoke-Wslc -Arguments @("container", "stop", $AppContainer)
        if ($StopRes.ExitCode -ne 0) {
            throw "Failed to stop '$AppContainer': $($StopRes.Output)"
        }
        $AppStoppedByScript = $true
    }

    # 1. Database Backup (logical dump inside container -> gzip -> wslc cp)
    $DbArchive = Join-Path $StagingDir "openemr-db.sql.gz"
    $ContainerDbTmp = "/tmp/openemr-db-$Timestamp.sql.gz"
    Write-Log "Dumping MariaDB from '$DbContainer'..."
    try {
        $DumpCmd = "DUMP_BIN=`$(command -v mariadb-dump || command -v mysqldump) && `$DUMP_BIN -u'$DbRootUser' --single-transaction --routines --triggers --events --all-databases | gzip > '$ContainerDbTmp'"
        $DumpRes = Invoke-Wslc -Arguments @("exec", "-e", "MYSQL_PWD=$DbRootPassword", $DbContainer, "sh", "-c", $DumpCmd)
        if ($DumpRes.ExitCode -ne 0) {
            throw "Database dump failed: $($DumpRes.Output)"
        }

        $CopyDb = Invoke-Wslc -Arguments @("cp", "${DbContainer}:$ContainerDbTmp", $DbArchive)
        if ($CopyDb.ExitCode -ne 0) {
            throw "Failed to copy database dump out of '$DbContainer': $($CopyDb.Output)"
        }
    }
    finally {
        Invoke-Wslc -Arguments @("exec", $DbContainer, "rm", "-f", $ContainerDbTmp) | Out-Null
    }

    if (-not (Test-Path $DbArchive) -or (Get-Item $DbArchive).Length -eq 0) {
        throw "Database archive '$DbArchive' is missing or empty."
    }
    Write-Log ("Database dump saved ({0:N2} MB)." -f ((Get-Item $DbArchive).Length / 1MB))

    # 2. Sites Volume Backup (contents of sites/ packed at archive root '.')
    $SitesArchive = Join-Path $StagingDir "openemr-sites.tar.gz"
    if ($AppWasRunning -and -not $AppStoppedByScript) {
        $ContainerSitesTmp = "/tmp/openemr-sites-$Timestamp.tar.gz"
        Write-Log "Archiving OpenEMR sites from running container '$AppContainer'..."
        try {
            $TarRes = Invoke-Wslc -Arguments @("exec", $AppContainer, "tar", "-czf", $ContainerSitesTmp, "-C", "/var/www/localhost/htdocs/openemr/sites", ".")
            if ($TarRes.ExitCode -ne 0) {
                throw "Failed to archive sites in '$AppContainer': $($TarRes.Output)"
            }
            $CopySites = Invoke-Wslc -Arguments @("cp", "${AppContainer}:$ContainerSitesTmp", $SitesArchive)
            if ($CopySites.ExitCode -ne 0) {
                throw "Failed to copy sites archive out of '$AppContainer': $($CopySites.Output)"
            }
        }
        finally {
            Invoke-Wslc -Arguments @("exec", $AppContainer, "rm", "-f", $ContainerSitesTmp) | Out-Null
        }
    }
    else {
        Write-Log "Archiving named volume '$SitesVolume' via temporary alpine container..."
        $VolTarRes = Invoke-Wslc -Arguments @(
            "run", "--rm",
            "-v", "${SitesVolume}:/data",
            "-v", "${StagingDir}:/backup",
            "alpine",
            "tar", "-czf", "/backup/openemr-sites.tar.gz", "-C", "/data", "."
        )
        if ($VolTarRes.ExitCode -ne 0) {
            throw "Failed to archive volume '$SitesVolume': $($VolTarRes.Output)"
        }
    }

    if (-not (Test-Path $SitesArchive) -or (Get-Item $SitesArchive).Length -eq 0) {
        throw "Sites archive '$SitesArchive' is missing or empty."
    }
    Write-Log ("Sites archive saved ({0:N2} MB)." -f ((Get-Item $SitesArchive).Length / 1MB))

    # 3. Manifest with image versions & SHA-256 hashes
    $DbHash = (Get-FileHash -Path $DbArchive -Algorithm SHA256).Hash
    $SitesHash = (Get-FileHash -Path $SitesArchive -Algorithm SHA256).Hash
    $ManifestPath = Join-Path $StagingDir "manifest.txt"
    @(
        "timestamp=$Timestamp"
        "created_at=$(Get-Date -Format 'o')"
        "quiesced=$AppStoppedByScript"
        "db_container=$DbContainer"
        "db_image=$($DbInfo.Image)"
        "app_container=$AppContainer"
        "app_image=$($AppInfo.Image)"
        "sites_volume=$SitesVolume"
        "openemr-db.sql.gz.sha256=$DbHash"
        "openemr-sites.tar.gz.sha256=$SitesHash"
    ) | Set-Content -Path $ManifestPath -Encoding UTF8

    Move-Item -Path $StagingDir -Destination $FinalDir
    Write-Log "Backup finalized at '$FinalDir'."

    # 4. Retention pruning
    if ($KeepDays -gt 0) {
        $Cutoff = (Get-Date).AddDays(-$KeepDays)
        $OldBackups = Get-ChildItem -Path $BackupRoot -Directory | Where-Object {
            $_.Name -match '^\d{8}-\d{6}$' -and $_.LastWriteTime -lt $Cutoff
        }
        foreach ($Dir in $OldBackups) {
            Write-Log "Removing expired backup '$($Dir.FullName)' (older than $KeepDays days)..."
            Remove-Item -Path $Dir.FullName -Recurse -Force
        }
    }

    Write-Log "=== OpenEMR wslc backup completed successfully ==="
    exit 0
}
catch {
    Write-Log "ERROR: $($_.Exception.Message)"
    if (Test-Path $StagingDir) {
        Remove-Item -Path $StagingDir -Recurse -Force -ErrorAction SilentlyContinue
    }
    exit 1
}
finally {
    if ($AppStoppedByScript) {
        Write-Log "Restarting '$AppContainer'..."
        $RestartRes = Invoke-Wslc -Arguments @("container", "start", $AppContainer)
        if ($RestartRes.ExitCode -ne 0) {
            Write-Log "WARNING: Failed to restart '$AppContainer': $($RestartRes.Output)"
        }
    }
}
