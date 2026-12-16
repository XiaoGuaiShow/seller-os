# Stop the hidden/background SellerOS Windows backend.

Set-StrictMode -Version Latest
$ErrorActionPreference = "SilentlyContinue"

$RepoRoot = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$PidFile = Join-Path $RepoRoot "data\selleros.pid"
$Stopped = $false

# Never stop another installation just because its port or executable name matches.
$ServerExe = Join-Path $RepoRoot "SellerOS.exe"
$VenvPy = Join-Path $RepoRoot "server\.venv\Scripts\python.exe"
if (Test-Path $PidFile) {
    $pidText = (Get-Content $PidFile -Raw).Trim()
    if ($pidText -match '^\d+$') {
        $proc = Get-Process -Id ([int]$pidText) -ErrorAction SilentlyContinue
        if ($proc -and ($proc.Path -eq $ServerExe -or $proc.Path -eq $VenvPy)) {
            Stop-Process -Id $proc.Id -Force
            $Stopped = $true
        }
    }
    Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
}

# A foreground Python launch does not have a PID file.
$listener = Get-NetTCPConnection -LocalPort 8001 -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
if ($listener) {
    $proc = Get-Process -Id $listener.OwningProcess -ErrorAction SilentlyContinue
    if ($proc -and $proc.Path -eq $VenvPy) {
        Stop-Process -Id $proc.Id -Force
        $Stopped = $true
    }
}

# The packaged agent-serve runs from the same absolute path as the backend.
foreach ($proc in (Get-Process -Name SellerOS -ErrorAction SilentlyContinue)) {
    if ($proc.Path -eq $ServerExe) {
        Stop-Process -Id $proc.Id -Force
        $Stopped = $true
    }
}

if ($Stopped) {
    Write-Host "[SellerOS] Background service stopped." -ForegroundColor Green
} else {
    Write-Host "[SellerOS] No running background service found." -ForegroundColor Yellow
}
