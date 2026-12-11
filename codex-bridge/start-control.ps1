# Codex 控制服务 —— Windows 启动器
# 在 127.0.0.1:4510 上监听，供飞书桥的 /codex 命令调用。
#
# 用法：
#   powershell -NoProfile -ExecutionPolicy Bypass -File start-control.ps1
#
# 前置条件：
#   1. Codex CLI 已安装并登录（codex login）
#   2. Codex appserver 在 ws://127.0.0.1:4507 可连
#   3. pip install websockets

$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path

if (-not $env:DSH_CODEX_CONTROL_PORT) { $env:DSH_CODEX_CONTROL_PORT = '4510' }
if (-not $env:DSH_CODEX_CONTROL_HOST) { $env:DSH_CODEX_CONTROL_HOST = '127.0.0.1' }

Write-Host "Codex 控制服务 -> tcp://$($env:DSH_CODEX_CONTROL_HOST):$($env:DSH_CODEX_CONTROL_PORT)"

while ($true) {
    try {
        python "$here\service.py"
    } catch {
        Write-Warning "控制服务异常退出：$_"
    }
    Write-Host "5 秒后重启..."
    Start-Sleep -Seconds 5
}
