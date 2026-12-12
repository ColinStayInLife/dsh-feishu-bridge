# start-codex-stack.ps1 — 幂等启动 Codex 控制栈（app-server + control service）
# 由计划任务 DSH-Codex-Stack 在登录时调用；也可手动跑。
$ErrorActionPreference = 'Continue'

$cb     = Join-Path $env:USERPROFILE '.dsh\codex-bridge'
$logs   = Join-Path $cb 'logs'
$token  = Join-Path $cb 'appserver.token'
$python = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python310\python.exe'
New-Item -ItemType Directory -Path $logs -Force | Out-Null

function Port($p) {
    (Test-NetConnection -ComputerName 127.0.0.1 -Port $p -InformationLevel Quiet -WarningAction SilentlyContinue)
}

# --- 1) Codex app-server：ws://127.0.0.1:4507 ---
if (Port 4507) {
    Write-Host '[OK]   app-server 已在 4507'
} else {
    if (-not (Test-Path $token)) {
        $t = -join ((48..57) + (97..102) | Get-Random -Count 64 | ForEach-Object { [char]$_ })
        Set-Content -Path $token -Value $t -Encoding ASCII -NoNewline
        Write-Host '[INFO] 已生成 appserver.token'
    }
    $inner = "& codex app-server --listen 'ws://127.0.0.1:4507' --ws-auth capability-token --ws-token-file '$token' *> '$(Join-Path $logs 'appserver.log')'"
    Start-Process powershell.exe -ArgumentList @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-WindowStyle', 'Hidden', '-Command', $inner) -WindowStyle Hidden
    for ($i = 0; $i -lt 15; $i++) {
        Start-Sleep -Seconds 2
        if (Port 4507) { Write-Host "[OK]   app-server 已起（$((($i + 1) * 2))s）"; break }
    }
    if (-not (Port 4507)) { Write-Host '[FAIL] app-server 未起来，看 logs\appserver.log' }
}

# --- 2) 控制服务：tcp://127.0.0.1:4510 ---
if (Port 4510) {
    Write-Host '[OK]   control service 已在 4510'
} else {
    if (-not (Test-Path $python)) { Write-Host "[FAIL] 找不到 Python: $python"; exit 1 }
    Start-Process -FilePath $python -ArgumentList "`"$cb\service.py`"" -WindowStyle Hidden `
        -RedirectStandardError (Join-Path $logs 'control.err.log') `
        -RedirectStandardOutput (Join-Path $logs 'control.out.log')
    for ($i = 0; $i -lt 10; $i++) {
        Start-Sleep -Seconds 2
        if (Port 4510) { Write-Host "[OK]   control service 已起（$((($i + 1) * 2))s）"; break }
    }
    if (-not (Port 4510)) { Write-Host '[FAIL] control service 未起来，看 logs\control.err.log' }
}

# --- 3) 自检 ---
& $python (Join-Path $cb 'client.py') status 2>&1 | ForEach-Object { "       $_" }
