# ============================================================================
# Codex 控制通道 —— Windows 一键安装（幂等，可重复执行）
#
# 目标：让飞书对话里的 `/codex <任务>` 真正可用。
#
# 为什么需要这个脚本：
#   bridge.py 里有 /codex 路由，codex_commands.py 也在仓库里，但它依赖
#   `~/.dsh/codex-bridge/client.py`。该文件缺失时 bridge.py 的
#   `except ImportError` 会把 codex 静默降级成空实现 —— /codex 发出去
#   毫无反应、日志也无报错。本脚本就是把这个依赖补齐并验证链路。
#
# 用法（在仓库根目录执行）：
#   powershell -NoProfile -ExecutionPolicy Bypass -File codex-bridge\install-codex.ps1
#
# 可选参数：
#   -Dest <路径>   安装目标目录（默认 %USERPROFILE%\.dsh\codex-bridge）
#   -SkipTask      不注册登录自启计划任务
#   -StartNow      安装完立刻拉起控制服务（前台，便于看日志；Ctrl+C 退出）
#
# 退出码：0=全部就绪 1=有阻塞项（见输出末尾的「待解决」）
# ============================================================================
[CmdletBinding()]
param(
    [string]$Dest = (Join-Path $env:USERPROFILE '.dsh\codex-bridge'),
    [switch]$SkipTask,
    [switch]$StartNow
)

$ErrorActionPreference = 'Stop'
$script:problems = @()

function Write-Step([string]$msg) { Write-Host "`n=== $msg ===" -ForegroundColor Cyan }
function Write-Ok([string]$msg)   { Write-Host "  [OK]   $msg" -ForegroundColor Green }
function Write-Warn2([string]$msg){ Write-Host "  [WARN] $msg" -ForegroundColor Yellow }
function Write-Bad([string]$msg)  {
    Write-Host "  [FAIL] $msg" -ForegroundColor Red
    $script:problems += $msg
}

# ---------------------------------------------------------------- 0. 定位源码
Write-Step '0. 定位仓库源码'
$repoRoot = $null
foreach ($cand in @((Get-Location).Path, (Split-Path -Parent $PSScriptRoot))) {
    if (Test-Path (Join-Path $cand 'codex-bridge\client.py')) { $repoRoot = $cand; break }
}
if (-not $repoRoot) {
    Write-Bad '找不到 codex-bridge\client.py。请在仓库根目录、或用 -File 指向本脚本所在仓库执行。'
    exit 1
}
$srcBridge = Join-Path $repoRoot 'codex-bridge'
Write-Ok "源码目录: $srcBridge"

# ---------------------------------------------------------------- 1. 找 Python
Write-Step '1. 检查 Python'
$python = $null
foreach ($cand in @('python', 'python3', 'py')) {
    $cmd = Get-Command $cand -ErrorAction SilentlyContinue
    if (-not $cmd) { continue }
    $ver = & $cand --version 2>&1
    if ($LASTEXITCODE -eq 0 -and "$ver" -match 'Python 3\.(\d+)' -and [int]$Matches[1] -ge 8) {
        $python = $cand
        Write-Ok "$cand -> $ver"
        break
    }
}
if (-not $python) {
    Write-Bad '未找到 Python 3.8+。装一个：winget install Python.Python.3.12'
    exit 1
}

# ---------------------------------------------------------------- 2. 拷文件
Write-Step "2. 安装到 $Dest"
New-Item -ItemType Directory -Force -Path $Dest | Out-Null
$files = @('client.py', 'service.py', 'start-control.ps1')
foreach ($f in $files) {
    $src = Join-Path $srcBridge $f
    if (-not (Test-Path $src)) { Write-Warn2 "源码缺 $f（跳过）"; continue }
    Copy-Item $src (Join-Path $Dest $f) -Force
    Write-Ok "已写入 $f"
}
# 运行时文件不该被覆盖；但如果目录是新的，创建空目录占位
Write-Ok "目标目录就绪: $Dest"

# ---------------------------------------------------------------- 3. 装依赖
Write-Step '3. 安装 Python 依赖 (websockets)'
& $python -m pip install --quiet --disable-pip-version-check websockets 2>&1 | ForEach-Object {
    if ($_ -match 'ERROR') { Write-Warn2 $_ }
}
$depCheck = & $python -c "import websockets, sys; print(websockets.__version__)" 2>&1
if ($LASTEXITCODE -eq 0) {
    Write-Ok "websockets $depCheck"
} else {
    Write-Bad "websockets 导入失败：$depCheck"
}

# ---------------------------------------------------------------- 4. 语法/导入自检
Write-Step '4. 代码自检'
$importTest = & $python -c @"
import sys
sys.path.insert(0, r'$Dest')
from client import call, describe_transport
print('transport=' + describe_transport())
"@ 2>&1
if ($LASTEXITCODE -eq 0) {
    Write-Ok "client 可导入 ($importTest)"
} else {
    Write-Bad "client 导入失败：$importTest"
}

# ---------------------------------------------------------------- 5. Codex CLI
Write-Step '5. 检查 Codex CLI'
$codexCmd = Get-Command codex -ErrorAction SilentlyContinue
if ($codexCmd) {
    $cv = & codex --version 2>&1 | Select-Object -First 1
    Write-Ok "codex -> $cv"
} else {
    Write-Warn2 '未找到 codex 命令。控制服务能起，但执行会失败。装法见 https://github.com/openai/codex'
}

# ---------------------------------------------------------------- 6. appserver
Write-Step '6. 检查 Codex appserver (ws://127.0.0.1:4507)'
$wsOk = $false
try {
    $tcp = New-Object System.Net.Sockets.TcpClient
    $iar = $tcp.BeginConnect('127.0.0.1', 4507, $null, $null)
    if ($iar.AsyncWaitHandle.WaitOne(2000) -and $tcp.Connected) { $wsOk = $true }
    $tcp.Close()
} catch { }
if ($wsOk) {
    Write-Ok '4507 端口可连'
} else {
    Write-Warn2 '4507 未监听。appserver 没起来时 /codex 能收到任务但执行会挂。'
    Write-Warn2 '如果你平时是手动开 Codex 的，先开一次再试。'
}

# ---------------------------------------------------------------- 7. 桥是否装了
Write-Step '7. 检查飞书桥是否已装（/codex 的路由方）'
$bridgePy = Join-Path $env:USERPROFILE '.dsh\feishu-bridge\bridge.py'
if (Test-Path $bridgePy) {
    $hasCodex = Select-String -Path $bridgePy -Pattern 'from codex_commands import' -Quiet
    if ($hasCodex) { Write-Ok '桥里有 codex 路由' }
    else { Write-Bad '桥没有 codex 路由 —— 需要更新到含该路由的 bridge.py' }
} else {
    Write-Warn2 "没找到 $bridgePy —— 飞书桥还没装，/codex 无从触发（先装桥）"
}

# ---------------------------------------------------------------- 8. 端到端自检
Write-Step '8. 端到端自检（起服务 -> 调 status -> 收摊）'
$port = 4510
$env:DSH_CODEX_CONTROL_PORT = "$port"
$listening = $false
try {
    $tcp = New-Object System.Net.Sockets.TcpClient
    $iar = $tcp.BeginConnect('127.0.0.1', $port, $null, $null)
    if ($iar.AsyncWaitHandle.WaitOne(800) -and $tcp.Connected) { $listening = $true }
    $tcp.Close()
} catch { }

$tmpLog = Join-Path $env:TEMP 'codex-control-selftest.log'
if ($listening) {
    Write-Ok "$port 已有控制服务在跑，跳过启动"
} else {
    Write-Host "  临时启动服务（最多等 6 秒）..."
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $python
    $psi.Arguments = "`"$(Join-Path $Dest 'service.py')`""
    $psi.WorkingDirectory = $Dest
    $psi.UseShellExecute = $false
    $psi.RedirectStandardError = $true
    $psi.RedirectStandardOutput = $true
    $psi.EnvironmentVariables['DSH_CODEX_CONTROL_PORT'] = "$port"
    $proc = [System.Diagnostics.Process]::Start($psi)
    Start-Sleep -Seconds 3
    if (-not $proc.HasExited) { Write-Ok "服务已起 (PID $($proc.Id))" } else {
        Write-Bad "服务启动即退出：$($proc.StandardError.ReadToEnd())"
    }
    # 调用一次
    $statusOut = & $python (Join-Path $Dest 'client.py') 'status' 2>&1
    if ($LASTEXITCODE -eq 0 -or "$statusOut" -match '尚未选择会话') {
        Write-Ok "端到端连通（status 有响应）"
    } else {
        Write-Bad "status 调用失败：$statusOut"
    }
    if (-not $proc.HasExited) { $proc.Kill(); Write-Ok '自检服务已停止' }
}

# ---------------------------------------------------------------- 9. 计划任务
if (-not $SkipTask) {
    Write-Step '9. 注册登录自启计划任务 (DSH-Codex-Control)'
    $taskName = 'DSH-Codex-Control'
    $psExe = (Get-Command powershell.exe).Source
    $startScript = Join-Path $Dest 'start-control.ps1'
    $action = "`"$psExe`" -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$startScript`""
    $existing = schtasks /Query /TN $taskName 2>$null
    if ($LASTEXITCODE -eq 0) {
        Write-Ok "任务已存在，先删除再建"
        schtasks /Delete /TN $taskName /F | Out-Null
    }
    schtasks /Create /TN $taskName /SC ONLOGON /RL LIMITED /TR $action /F | Out-Null
    if ($LASTEXITCODE -eq 0) { Write-Ok "已注册 $taskName" }
    else { Write-Bad "计划任务注册失败（可加 -SkipTask 跳过，改手动启动）" }
} else {
    Write-Step '9. 跳过计划任务 (-SkipTask)'
}

# ---------------------------------------------------------------- 汇总
Write-Step '安装结果'
if ($script:problems.Count -eq 0) {
    Write-Host '  全部就绪。' -ForegroundColor Green
    Write-Host ''
    Write-Host '  下一步：'
    Write-Host '    1) 重启飞书桥（让它重新 import，拿到 CodexChannel）'
    Write-Host '    2) 在飞书里发:  /codex 状态'
    Write-Host '    3) 首次用:      /codex 新建 我的任务'
    Write-Host '    4) 之后直接:    /codex <你要它干的活>'
    exit 0
} else {
    Write-Host '  有阻塞项需要处理：' -ForegroundColor Red
    $script:problems | ForEach-Object { Write-Host "    - $_" -ForegroundColor Red }
    exit 1
}
