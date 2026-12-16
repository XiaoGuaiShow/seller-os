# SellerOS Windows x64 one-click updater.
#
# Safe update for GitHub Release ZIP installs:
#   1. download and verify the latest SellerOS-Windows-x64.zip
#   2. stop the background server
#   3. copy new program files over the current folder
#   4. keep user data/config: data\, logs\, server\.env
#   5. restart SellerOS.exe

param(
    [string]$DownloadUrl = "https://github.com/XiaoGuaiShow/seller-os/releases/latest/download/SellerOS-Windows-x64.zip",
    # Pre-downloaded bundle (the in-app updater downloads with live progress and
    # hands the file here) -- skips the Invoke-WebRequest step entirely.
    [string]$ZipPath = "",
    [switch]$NonInteractive
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

# Capture the param before the script reuses $ZipPath as its temp-file variable
# further down (otherwise the param value would be clobbered).
$ZipPathParam = ""
if ($ZipPath -and (Test-Path $ZipPath)) { $ZipPathParam = (Resolve-Path $ZipPath).Path }

$RepoRoot = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $RepoRoot

# Always record the run to logs\update.log. The updater often runs hidden (from
# the .bat / in-app button), so without this a failure leaves no trace and is
# impossible to diagnose. Best-effort: never let logging break the update.
try {
    $LogDir = Join-Path $RepoRoot "logs"
    if (-not (Test-Path $LogDir)) { New-Item -ItemType Directory -Force -Path $LogDir | Out-Null }
    Start-Transcript -Path (Join-Path $LogDir "update.log") -Append -Force | Out-Null
} catch {}

function Write-Info($msg) { Write-Host "[SellerOS] $msg" -ForegroundColor Green }
function Write-Warn($msg) { Write-Host "[SellerOS] WARN: $msg" -ForegroundColor Yellow }
function Write-Fail($msg) {
    Write-Host "[SellerOS] ERROR: $msg" -ForegroundColor Red
    if (-not $NonInteractive -and $env:SELLER_OS_NONINTERACTIVE -ne "1") {
        Read-Host "Press Enter to exit"
    }
    exit 1
}

function Stop-SellerOS {
    $StopScript = Join-Path $RepoRoot "scripts\stop-hidden.ps1"
    if (Test-Path $StopScript) {
        & powershell -NoProfile -ExecutionPolicy Bypass -File $StopScript
        return
    }
    Write-Fail "Missing scripts/stop-hidden.ps1. Update cancelled."
}

function Find-PackageRoot($ExtractDir) {
    $directExe = Join-Path $ExtractDir "SellerOS.exe"
    if (Test-Path $directExe) { return $ExtractDir }

    $dirs = Get-ChildItem $ExtractDir -Directory
    foreach ($d in $dirs) {
        if (Test-Path (Join-Path $d.FullName "SellerOS.exe")) { return $d.FullName }
    }
    return $null
}

Write-Host ""
Write-Host "=======================================================" -ForegroundColor Green
Write-Host "  SellerOS Windows x64 updater" -ForegroundColor Green
Write-Host "=======================================================" -ForegroundColor Green
Write-Host ""
Write-Host "  Keeps:   data\, logs\, server\.env"
Write-Host "  Updates: program files, frontend, scripts, docs"
Write-Host ""

$EnvFile = Join-Path $RepoRoot "server\.env"
$DataDir = Join-Path $RepoRoot "data"
if (-not (Test-Path $DataDir)) { New-Item -ItemType Directory -Force -Path $DataDir | Out-Null }

$TempRoot = Join-Path $env:TEMP ("SellerOSUpdate-" + [Guid]::NewGuid().ToString("N"))
$ZipPath = Join-Path $TempRoot "SellerOS-Windows-x64.zip"
$ExtractDir = Join-Path $TempRoot "extract"
$EnvBackup = Join-Path $TempRoot "server.env.backup"

try {
    New-Item -ItemType Directory -Force -Path $TempRoot, $ExtractDir | Out-Null
    if (Test-Path $EnvFile) { Copy-Item $EnvFile $EnvBackup -Force }

    if ($ZipPathParam) {
        Write-Info "Using pre-downloaded package: $ZipPathParam"
        Copy-Item $ZipPathParam $ZipPath -Force
    } else {
        Write-Info "Downloading latest Windows x64 package..."
        Invoke-WebRequest -Uri $DownloadUrl -OutFile $ZipPath -UseBasicParsing
    }

    Write-Info "Extracting update package..."
    Expand-Archive -Path $ZipPath -DestinationPath $ExtractDir -Force
    # Strip the Mark-of-the-Web (Zone.Identifier) the download carries, so Windows
    # SmartScreen / antivirus do not block the freshly-copied exe or the _internal\
    # DLLs at launch. Best-effort -- never let it abort the update.
    try { Get-ChildItem $ExtractDir -Recurse -File | Unblock-File -ErrorAction SilentlyContinue } catch {}
    $PackageRoot = Find-PackageRoot $ExtractDir
    if (-not $PackageRoot) { Write-Fail "Invalid update package: SellerOS.exe not found." }

    Write-Info "Stopping background service..."
    Stop-SellerOS

    # Wait for this installation and its agent-serve to release the package.
    $ServerExePath = Join-Path $RepoRoot "SellerOS.exe"
    for ($i = 0; $i -lt 30; $i++) {
        Get-Process -Name SellerOS -ErrorAction SilentlyContinue |
            Where-Object { $_.Path -eq $ServerExePath } |
            Stop-Process -Force -ErrorAction SilentlyContinue
        $portBusy = $null
        try { $portBusy = Get-NetTCPConnection -LocalPort 8001 -State Listen -ErrorAction SilentlyContinue } catch {}
        $procLeft = $null
        try { $procLeft = Get-Process -Name SellerOS -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $ServerExePath } } catch {}
        $locked = $false
        if (Test-Path $ServerExePath) {
            try { $fs = [System.IO.File]::Open($ServerExePath, 'Open', 'ReadWrite', 'None'); $fs.Close() }
            catch { $locked = $true }
        }
        if (-not $portBusy -and -not $procLeft -and -not $locked) { break }
        Start-Sleep -Milliseconds 500
    }

    if ($locked -or $procLeft -or $portBusy) { Write-Fail "SellerOS or port 8001 is still busy. Program files were not changed." }

    Write-Info "Copying program files while keeping data and config..."
    $robocopyArgs = @(
        $PackageRoot,
        $RepoRoot,
        "/E",
        "/XD", "data", "logs", ".git",
        "/XF", ".env",
        "/R:2",
        "/W:1",
        "/NFL",
        "/NDL",
        "/NP"
    )
    & robocopy @robocopyArgs | Out-Host
    $rc = $LASTEXITCODE
    if ($rc -gt 7) { Write-Fail "File copy failed, robocopy exit code: $rc" }

    if ((Test-Path $EnvBackup) -and -not (Test-Path $EnvFile)) {
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $EnvFile) | Out-Null
        Copy-Item $EnvBackup $EnvFile -Force
    }

    $ServerExe = Join-Path $RepoRoot "SellerOS.exe"
    if (-not (Test-Path $ServerExe)) { Write-Fail "SellerOS.exe not found after update." }

    Write-Info "Starting SellerOS..."
    Start-Process -FilePath $ServerExe -WorkingDirectory $RepoRoot | Out-Null
    Write-Host ""
    Write-Info "Update complete. Data and config were preserved."
} catch {
    Write-Fail $_
} finally {
    try { Remove-Item -Recurse -Force $TempRoot -ErrorAction SilentlyContinue } catch {}
    if ($ZipPathParam) { try { Remove-Item -Force $ZipPathParam -ErrorAction SilentlyContinue } catch {} }
    try { Stop-Transcript | Out-Null } catch {}
}
