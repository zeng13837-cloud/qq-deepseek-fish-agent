# 大肥鱼项目环境准备 Step 2：设置 WSL2 默认版本并将 Docker Desktop 安装到 D 盘（重启后以管理员运行）
$ErrorActionPreference = "Stop"

$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
    Write-Host "正在请求管理员权限以安装 Docker Desktop 到 D 盘..." -ForegroundColor Yellow
    Start-Process powershell.exe -Verb RunAs -ArgumentList "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`""
    exit
}

$installer = "D:\dafeiyu-workspace\downloads\Docker Desktop Installer.exe"
$programDir = "D:\dafeiyu-workspace\docker\Program"
$wslDataDir = "D:\dafeiyu-workspace\docker\wsl"
$wslConfig = Join-Path $env:USERPROFILE ".wslconfig"

if (-not (Test-Path -LiteralPath $installer)) {
    Write-Host "未找到安装包: $installer" -ForegroundColor Red
    Read-Host "按回车键退出"
    exit 1
}

Write-Host "=== 1/4 检查内存封顶配置 .wslconfig ===" -ForegroundColor Cyan
if (Test-Path -LiteralPath $wslConfig) {
    Get-Content -LiteralPath $wslConfig
} else {
    Write-Host "未检测到 .wslconfig，将先写入 2GB 上限保护主力机内存..." -ForegroundColor Yellow
    Set-Content -LiteralPath $wslConfig -Value "[wsl2]`r`nmemory=2GB`r`nprocessors=2`r`nswap=2GB" -Encoding ASCII
}

Write-Host "=== 2/4 更新 WSL2 内核并设置默认版本为 WSL 2 ===" -ForegroundColor Cyan
& wsl.exe --update
& wsl.exe --set-default-version 2
if ($LASTEXITCODE -ne 0) {
    Write-Host "设置 wsl --set-default-version 2 失败（请确认已执行 Step 1 并重启电脑，或手动安装微软官方 WSL2 内核更新包）。" -ForegroundColor Red
    Read-Host "按回车键退出"
    exit $LASTEXITCODE
}

Write-Host "=== 3/4 准备 D 盘目标目录 ===" -ForegroundColor Cyan
New-Item -ItemType Directory -Force -Path $programDir | Out-Null
New-Item -ItemType Directory -Force -Path $wslDataDir | Out-Null

Write-Host "=== 4/4 执行 Docker Desktop 安装（程序与 WSL 数据全部落盘至 D 盘） ===" -ForegroundColor Cyan
Write-Host "程序目录: $programDir"
Write-Host "数据目录: $wslDataDir"
$argsList = @(
    "install",
    "--accept-license",
    "--backend=wsl-2",
    "--installation-dir=`"$programDir`"",
    "--wsl-default-data-root=`"$wslDataDir`""
)
$proc = Start-Process -FilePath $installer -ArgumentList $argsList -Wait -PassThru
if ($proc.ExitCode -ne 0) {
    Write-Host "Docker Desktop 安装返回非零状态码: $($proc.ExitCode)" -ForegroundColor Red
    Read-Host "按回车键退出"
    exit $proc.ExitCode
}

Write-Host ""
Write-Host "Docker Desktop 安装完成！如提示注销或重启请按提示操作。" -ForegroundColor Green
Write-Host "首次启动后，别忘了在 Settings -> Resources -> Proxies 中填入本地代理 http://127.0.0.1:7890。" -ForegroundColor Yellow
Read-Host "按回车键关闭窗口"
