# SellerOS Windows x64 免 Python 安装器
#
# 用于 GitHub Release 的 SellerOS-Windows-x64.zip：
#   1. 不安装 Python / Node
#   2. 生成 server\.env（随机密钥 + 管理员密码，并写入本机登录信息文件）
#   3. 创建桌面快捷方式（常驻控制窗口，关闭窗口即停止服务）
#   4. 自动启动控制窗口并打开浏览器

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $RepoRoot

function Write-Info($msg) { Write-Host "[SellerOS] $msg" -ForegroundColor Green }
function Write-Warn($msg) { Write-Host "[SellerOS] 注意: $msg" -ForegroundColor Yellow }
function Write-Fail($msg) { Write-Host "[SellerOS] 错误: $msg" -ForegroundColor Red; Read-Host "按回车退出"; exit 1 }
function Get-DesktopCandidates {
    $Candidates = @()
    try { $Candidates += [Environment]::GetFolderPath("Desktop") } catch {}
    try { $Candidates += (New-Object -ComObject WScript.Shell).SpecialFolders.Item("Desktop") } catch {}
    if ($env:OneDrive) { $Candidates += (Join-Path $env:OneDrive "Desktop") }
    if ($env:PUBLIC) { $Candidates += (Join-Path $env:PUBLIC "Desktop") }
    return $Candidates | Where-Object { $_ -and (Test-Path $_) } | Select-Object -Unique
}
function Save-Credentials($Password) {
    $CredText = @"
SellerOS 本机登录信息

访问地址: http://127.0.0.1:8001
用户名: admin
密码: $Password

首次登录后可在「系统配置 -> 账号安全」修改密码。
请只保存在自己的电脑上，不要发给他人。
"@
    $CredText | Out-File -FilePath $CredFile -Encoding utf8
    foreach ($Desktop in Get-DesktopCandidates) {
        try { $CredText | Out-File -FilePath (Join-Path $Desktop "SellerOS 登录信息.txt") -Encoding utf8 } catch {}
    }
    return $CredFile
}

$ServerExe = "$RepoRoot\SellerOS.exe"
$Launcher = $ServerExe
$Stopper = "$RepoRoot\停止 SellerOS.bat"
$EnvFile = "$RepoRoot\server\.env"
$DataDir = "$RepoRoot\data"
$CredFile = "$DataDir\SellerOS 登录信息.txt"

if (-not (Test-Path $ServerExe)) { Write-Fail "未找到 SellerOS.exe。请确认下载的是 SellerOS-Windows-x64.zip。" }
if (-not (Test-Path "$RepoRoot\client\dist\index.html")) { Write-Fail "未找到 client\dist\index.html，发行包不完整。" }
if (-not (Test-Path "$RepoRoot\server")) { New-Item -ItemType Directory -Path "$RepoRoot\server" | Out-Null }
if (-not (Test-Path $DataDir)) { New-Item -ItemType Directory -Path $DataDir | Out-Null }

if (Test-Path $EnvFile) {
    Write-Warn ".env 已存在 — 跳过生成（如需重置请删除后重跑）。"
    try {
        $ExistingPwLine = Get-Content $EnvFile | Where-Object { $_ -match '^ADMIN_PASSWORD=(.*)$' } | Select-Object -First 1
        if ($ExistingPwLine -match '^ADMIN_PASSWORD=(.*)$') {
            $ExistingPw = $Matches[1]
            Save-Credentials $ExistingPw | Out-Null
            Write-Host "  已根据现有 .env 重新保存登录信息：$CredFile" -ForegroundColor Yellow
        }
    } catch {}
} else {
    Write-Info "生成 server\.env..."
    $SecretBytes = New-Object byte[] 32
    [System.Security.Cryptography.RandomNumberGenerator]::Fill($SecretBytes)
    $Secret = [Convert]::ToBase64String($SecretBytes).TrimEnd('=').Replace('+', '-').Replace('/', '_')

    $Pw = $env:SELLER_OS_ADMIN_PASSWORD
    if (-not $Pw) { $Pw = $env:IVYEA_OPS_ADMIN_PASSWORD }
    if ([string]::IsNullOrWhiteSpace($Pw)) { $Pw = $env:ADMIN_PASSWORD }
    if ([string]::IsNullOrWhiteSpace($Pw)) {
        $PwBytes = New-Object byte[] 12
        [System.Security.Cryptography.RandomNumberGenerator]::Fill($PwBytes)
        $Pw = [Convert]::ToBase64String($PwBytes).TrimEnd('=').Replace('+', '-').Replace('/', '_')
    }

    @"
# 由 scripts\install-exe.ps1 生成，可按需修改。完整说明见 docs\CONFIG.md。
SELLER_OS_HOST=127.0.0.1
SELLER_OS_PORT=8001
SELLER_OS_DEV=0

# 会话签名密钥（保密，设好后不要改，否则所有人退出登录）
SELLER_OS_SECRET=$Secret

SELLER_OS_USER=admin
# Windows x64 免 Python 版不调用 bcrypt CLI；后端启动时会在内存中哈希此密码。
ADMIN_PASSWORD=$Pw

SELLER_OS_ALLOWED_ORIGINS=http://127.0.0.1:8001
"@ | Out-File -FilePath $EnvFile -Encoding utf8

    Write-Info "  server\.env 已创建。"
    Save-Credentials $Pw | Out-Null
    Write-Host ""
    Write-Host "  登录信息已保存到：$CredFile" -ForegroundColor Yellow
}

try {
    $Desktop = @(Get-DesktopCandidates | Select-Object -First 1)[0]
    if (-not $Desktop) { throw "未找到桌面路径" }
    $WshShell = New-Object -ComObject WScript.Shell
    $Shortcut = $WshShell.CreateShortcut("$Desktop\SellerOS.lnk")
    $Shortcut.TargetPath = $Launcher
    $Shortcut.WorkingDirectory = $RepoRoot
    $Shortcut.Description = "启动 SellerOS 工作台（关闭窗口即停止服务）"
    $ShortcutIcon = "$RepoRoot\client\public\favicon.ico"
    if (Test-Path $ShortcutIcon) { $Shortcut.IconLocation = $ShortcutIcon }
    $Shortcut.Save()
    Write-Info "  桌面快捷方式已创建：SellerOS"
} catch {
    Write-Warn "桌面快捷方式创建失败（不影响使用），可手动双击 SellerOS.exe。"
}

Write-Host ""
Write-Host "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━" -ForegroundColor Green
Write-Host "  SellerOS Windows x64 安装完成！" -ForegroundColor Green
Write-Host "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━" -ForegroundColor Green
Write-Host ""
Write-Host "  以后双击桌面「SellerOS」会打开控制窗口；关闭窗口即停止服务。"
Write-Host "  登录信息文件：$CredFile"
Write-Host "  「停止 SellerOS.bat」仍作为备用停止入口。"
Write-Host "  如需排错，看 logs\selleros.err.log / logs\selleros.out.log。"
Write-Host ""
Write-Info "正在启动控制窗口并打开浏览器..."
Start-Process -FilePath $Launcher
try { Start-Process -FilePath $CredFile } catch {}
