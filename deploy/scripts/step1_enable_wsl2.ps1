# 大肥鱼项目环境准备 Step 1：启用 Windows 10 WSL2 底层功能（需管理员权限 + 重启生效）
$ErrorActionPreference = "Stop"

$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
    Write-Host "正在请求管理员权限以启用 WSL2..." -ForegroundColor Yellow
    Start-Process powershell.exe -Verb RunAs -ArgumentList "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`""
    exit
}

Write-Host "=== 1/2 启用适用于 Linux 的 Windows 子系统 (WSL) ===" -ForegroundColor Cyan
& dism.exe /online /enable-feature /featurename:Microsoft-Windows-Subsystem-Linux /all /norestart
if ($LASTEXITCODE -ne 0 -and $LASTEXITCODE -ne 3010) {
    Write-Host "启用 Microsoft-Windows-Subsystem-Linux 失败，退出码: $LASTEXITCODE" -ForegroundColor Red
    Read-Host "按回车键退出"
    exit $LASTEXITCODE
}

Write-Host "=== 2/2 启用虚拟机平台 (VirtualMachinePlatform) ===" -ForegroundColor Cyan
& dism.exe /online /enable-feature /featurename:VirtualMachinePlatform /all /norestart
if ($LASTEXITCODE -ne 0 -and $LASTEXITCODE -ne 3010) {
    Write-Host "启用 VirtualMachinePlatform 失败，退出码: $LASTEXITCODE" -ForegroundColor Red
    Read-Host "按回车键退出"
    exit $LASTEXITCODE
}

Write-Host ""
Write-Host "WSL2 系统功能已启用！请先保存好其他软件工作，立即【重启电脑】使其生效。" -ForegroundColor Green
Write-Host "重启完成后，请运行 step2_install_docker_d_drive.ps1 将 Docker Desktop 安装到 D 盘。" -ForegroundColor Green
Read-Host "按回车键关闭窗口"
