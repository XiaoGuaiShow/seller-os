# SellerOS optional component installer (Windows / PowerShell 5.1+)
#
# Components:
#   status      - show available tools (default)
#   legacy      - old Hermes compatibility chain
#   hermes      - official Hermes Agent installer
#   ollama      - Ollama + nomic-embed-text (local models)
#   codex       - Node.js + OpenAI Codex CLI
#   claude      - Node.js + Claude Code CLI

param(
    [ValidateSet("legacy", "hermes", "ollama", "codex", "claude", "status")]
    [string]$Component = "status"
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
$ScriptRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot = Split-Path -Parent $ScriptRoot

function Write-Info($msg) { Write-Host "[SellerOS] $msg" -ForegroundColor Green }
function Write-Warn($msg) { Write-Host "[SellerOS] WARN: $msg" -ForegroundColor Yellow }
function Test-Cmd($name) { return [bool](Get-Command $name -ErrorAction SilentlyContinue) }
function Refresh-Path {
    $machine = [Environment]::GetEnvironmentVariable("Path", "Machine")
    $user = [Environment]::GetEnvironmentVariable("Path", "User")
    $extras = @(
        "$env:USERPROFILE\.bun\bin",
        "$env:USERPROFILE\.hermes\bin",
        "$env:USERPROFILE\.hermes\node\bin",
        "$env:USERPROFILE\.selleros\node",
        "$env:USERPROFILE\.ivyeaops\node",
        "$RepoRoot\server\.venv\Scripts",
        "$env:LOCALAPPDATA\Programs\Ollama",
        "$env:USERPROFILE\.local\bin"
    )
    $env:Path = (($extras + $machine + $user) -join ";")
}

function Show-Status {
    Refresh-Path
    $hermes = Get-Command hermes -ErrorAction SilentlyContinue
    $ivyea = Get-Command ivyea -ErrorAction SilentlyContinue
    $bun = Get-Command bun -ErrorAction SilentlyContinue
    $node = Get-Command node -ErrorAction SilentlyContinue
    $npm = Get-Command npm -ErrorAction SilentlyContinue
    $ollama = Get-Command ollama -ErrorAction SilentlyContinue
    $codex = Get-Command codex -ErrorAction SilentlyContinue
    $claude = Get-Command claude -ErrorAction SilentlyContinue
    Write-Host "IvyeaAgent: $(if ($ivyea) { $ivyea.Source } else { 'not installed' })"
    Write-Host "Hermes: $(if ($hermes) { $hermes.Source } else { 'not installed' })"
    Write-Host "Bun:    $(if ($bun) { $bun.Source } else { 'not installed' })"
    Write-Host "Node:   $(if ($node) { $node.Source } else { 'not installed' })"
    Write-Host "npm:    $(if ($npm) { $npm.Source } else { 'not installed' })"
    Write-Host "Ollama: $(if ($ollama) { $ollama.Source } else { 'not installed' })"
    Write-Host "Codex:  $(if ($codex) { $codex.Source } else { 'not installed' })"
    Write-Host "Claude: $(if ($claude) { $claude.Source } else { 'not installed' })"
    Write-Host "Brain:  $env:USERPROFILE\brain"
    Write-Host "Ivyea:  $env:USERPROFILE\.ivyea\knowledge"
}

function Add-UserPath($dir) {
    if (-not (Test-Path $dir)) { return }
    $userPath = [Environment]::GetEnvironmentVariable("Path", "User")
    $parts = @()
    if ($userPath) { $parts = $userPath -split ";" | Where-Object { $_ } }
    if ($parts -notcontains $dir) {
        [Environment]::SetEnvironmentVariable("Path", (($parts + $dir) -join ";"), "User")
    }
    Refresh-Path
}

function Install-UserNode {
    Refresh-Path
    if (Test-Cmd "npm") {
        Write-Info "npm already installed: $((Get-Command npm).Source)"
        return
    }

    Write-Info "npm not found. Installing user-level Node.js LTS..."
    $arch = if ([Environment]::Is64BitOperatingSystem) { "x64" } else { "x86" }
    if (($env:PROCESSOR_ARCHITECTURE -eq "ARM64") -or ($env:PROCESSOR_ARCHITEW6432 -eq "ARM64")) { $arch = "arm64" }

    $base = "https://nodejs.org/dist/latest-v22.x"
    $sum = Invoke-RestMethod "$base/SHASUMS256.txt"
    $zipName = (($sum -split "`n") | ForEach-Object {
        if ($_ -match "(node-v[0-9.]+-win-$arch\.zip)") { $Matches[1] }
    } | Select-Object -First 1)
    if (-not $zipName) { throw "Could not find a Windows $arch Node.js LTS zip from nodejs.org." }

    $tmp = Join-Path $env:TEMP $zipName
    $targetRoot = "$env:USERPROFILE\.selleros"
    $nodeDir = Join-Path $targetRoot "node"
    $extractDir = Join-Path $targetRoot "node-extract"
    if (Test-Path $extractDir) { Remove-Item -Recurse -Force $extractDir }
    New-Item -ItemType Directory -Force -Path $targetRoot | Out-Null
    Invoke-WebRequest "$base/$zipName" -OutFile $tmp
    Expand-Archive -Path $tmp -DestinationPath $extractDir -Force

    $expanded = Get-ChildItem $extractDir -Directory | Select-Object -First 1
    if (-not $expanded) { throw "Node.js extraction failed." }
    if (Test-Path $nodeDir) { Remove-Item -Recurse -Force $nodeDir }
    Move-Item $expanded.FullName $nodeDir
    Remove-Item -Recurse -Force $extractDir
    Add-UserPath $nodeDir

    if (-not (Test-Cmd "npm")) { throw "Node.js was extracted, but npm is still not found. Restart SellerOS and retry." }
    Write-Info "Node.js installed: $((Get-Command node).Source)"
}

function Install-NpmPackage($commandName, $packageName) {
    Refresh-Path
    if (Test-Cmd $commandName) {
        Write-Info "$commandName already installed: $((Get-Command $commandName).Source)"
        return
    }
    Install-UserNode
    Refresh-Path
    $npm = Get-Command npm -ErrorAction SilentlyContinue
    if (-not $npm) { throw "npm not found. Cannot install $commandName." }
    Write-Info "Installing/updating ${commandName}: $packageName"
    & $npm.Source install -g $packageName
    if ($LASTEXITCODE -ne 0) { throw "npm install -g $packageName failed." }
    Refresh-Path
    if (-not (Test-Cmd $commandName)) {
        Write-Warn "$commandName was installed, but the command is not visible in this session. Restart SellerOS or recheck."
    } else {
        Write-Info "$commandName installed: $((Get-Command $commandName).Source)"
    }
}

function Install-Hermes {
    Refresh-Path
    if (Test-Cmd "hermes") {
        Write-Info "Hermes already installed: $((Get-Command hermes).Source)"
        return
    }
    Write-Info "Installing Hermes Agent..."
    Invoke-Expression (Invoke-RestMethod "https://hermes-agent.nousresearch.com/install.ps1")
    Refresh-Path
    if (Test-Cmd "hermes") {
        Write-Info "Hermes installed: $((Get-Command hermes).Source)"
    } else {
        Write-Warn "Hermes installer ran, but hermes is not visible in this session. Restart SellerOS or recheck."
    }
}

function Get-OllamaCommand {
    Refresh-Path
    $ollama = Get-Command ollama -ErrorAction SilentlyContinue
    if ($ollama) { return $ollama.Source }
    $fallback = "$env:LOCALAPPDATA\Programs\Ollama\ollama.exe"
    if (Test-Path $fallback) {
        Add-UserPath (Split-Path -Parent $fallback)
        return $fallback
    }
    return $null
}

function Install-Ollama {
    Refresh-Path
    $ollamaPath = Get-OllamaCommand
    if (-not $ollamaPath) {
        Write-Info "Installing Ollama..."
        $winget = Get-Command winget -ErrorAction SilentlyContinue
        if ($winget) {
            & $winget.Source install --id Ollama.Ollama --exact --silent --accept-source-agreements --accept-package-agreements
            if ($LASTEXITCODE -ne 0) { Write-Warn "winget install returned code $LASTEXITCODE; trying official installer." }
        }
        $ollamaPath = Get-OllamaCommand
        if (-not $ollamaPath) {
            $installer = Join-Path $env:TEMP "OllamaSetup.exe"
            Invoke-WebRequest "https://ollama.com/download/OllamaSetup.exe" -OutFile $installer -UseBasicParsing
            $p = Start-Process -FilePath $installer -ArgumentList "/S" -Wait -PassThru
            if ($p.ExitCode -ne 0) { Write-Warn "Ollama installer exited with code $($p.ExitCode)." }
        }
        Refresh-Path
        $ollamaPath = Get-OllamaCommand
    } else {
        Write-Info "Ollama already installed: $ollamaPath"
    }
    if (-not $ollamaPath) { throw "ollama command not found after installation." }

    Write-Info "Starting Ollama if needed..."
    try { Start-Process -FilePath $ollamaPath -ArgumentList "serve" -WindowStyle Hidden | Out-Null } catch {}
    Start-Sleep -Seconds 2

    Write-Info "Pulling local embedding model: nomic-embed-text"
    & $ollamaPath pull nomic-embed-text
    if ($LASTEXITCODE -ne 0) { throw "ollama pull nomic-embed-text failed." }

    Write-Info "Ollama ready: $ollamaPath"
}

if ($Component -eq "status") { Show-Status; exit 0 }
if ($Component -eq "legacy") { Install-Hermes }
if ($Component -eq "hermes") { Install-Hermes }
if ($Component -eq "ollama") { Install-Ollama }
if ($Component -eq "codex") { Install-NpmPackage "codex" "@openai/codex" }
if ($Component -eq "claude") { Install-NpmPackage "claude" "@anthropic-ai/claude-code" }
Show-Status
