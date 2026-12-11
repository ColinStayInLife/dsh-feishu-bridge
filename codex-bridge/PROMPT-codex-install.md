# 给 AI 的安装指令：在 Windows 上补装「飞书 /codex 控制通道」

> 用法：把本文件**全文**粘给 Windows 那台机器上的 AI（DSH / Claude / ChatGPT 均可）。
> 它会自己执行、自己验证、自己排错。你只需要在它问的时候回答。

---

## 你的任务

在这台 Windows 机器上，把**飞书桥的 `/codex` 控制通道**装通。

装好之后的效果：**在飞书对话里发 `/codex <任务>`，由本机的 Codex 执行；发普通消息，由 DeepSeek 回复。两条通道共用一个飞书对话，不用切换。**

## 背景（很重要，别跳过）

飞书桥的 `bridge.py` 里已经有 `/codex` 的路由，`codex_commands.py` 也在。但它依赖
`~/.dsh/codex-bridge/client.py`（`codex_commands.py` 第 10 行 `from client import call`）。

**这个文件缺失时，`bridge.py` 的 `except ImportError` 会把 Codex 静默降级成空实现** ——
表现为 `/codex xxx` 发出去毫无反应，日志里也**没有任何报错**。

所以你的核心工作是：把 `codex-bridge/` 的三个文件补齐并验证链路能通。

## 执行步骤

### 第 1 步：确认现状（先看清楚再动手）

依次检查并报告结果：

```powershell
# a) 飞书桥装了吗
Test-Path "$env:USERPROFILE\.dsh\feishu-bridge\bridge.py"

# b) 桥里有没有 codex 路由
Select-String -Path "$env:USERPROFILE\.dsh\feishu-bridge\bridge.py" -Pattern 'from codex_commands import'

# c) codex-bridge 目录在不在
Test-Path "$env:USERPROFILE\.dsh\codex-bridge\client.py"

# d) Python 版本（要 3.8+）
python --version

# e) Codex CLI 在不在
Get-Command codex -ErrorAction SilentlyContinue

# f) Codex appserver 端口活着吗
Test-NetConnection -ComputerName 127.0.0.1 -Port 4507 -InformationLevel Quiet
```

**如果 (a) 或 (b) 是 False** → 飞书桥本身还没装好或版本太旧，先停下来告诉我，别继续。

### 第 2 步：拿源码

仓库：`https://github.com/ColinStayInLife/dsh-feishu-bridge`

```powershell
cd $env:TEMP
git clone --depth 1 https://github.com/ColinStayInLife/dsh-feishu-bridge dsh-bridge-src
```

没有 git 的话：
```powershell
Invoke-WebRequest -Uri "https://github.com/ColinStayInLife/dsh-feishu-bridge/archive/refs/heads/main.zip" -OutFile dsh-bridge.zip
Expand-Archive dsh-bridge.zip -DestinationPath .
Rename-Item dsh-feishu-bridge-main dsh-bridge-src
```

### 第 3 步：跑一键安装脚本

```powershell
cd dsh-bridge-src
powershell -NoProfile -ExecutionPolicy Bypass -File codex-bridge\install-codex.ps1
```

**这个脚本是幂等的** —— 重复跑不会搞坏东西。它会自动：
拷文件 → 装 `websockets` → 语法自检 → 查 Codex CLI → 查 appserver →
起服务实测 `status` 调用 → 注册登录自启计划任务。

**看它的退出码**：
- `0` = 全部就绪，直接进第 5 步
- `1` = 有阻塞项，脚本末尾会列出「待解决」，逐条处理后再跑一次

### 第 4 步：排错（只在脚本报 FAIL 时做）

| 报错 | 原因 | 修法 |
|---|---|---|
| 找不到 `codex-bridge\client.py` | 没在仓库根目录跑 | `cd` 到含 `codex-bridge\` 的目录再执行 |
| 未找到 Python 3.8+ | 没装 Python | `winget install Python.Python.3.12`，重开终端 |
| `websockets` 导入失败 | pip 装失败 | `python -m pip install --upgrade pip` 后再装 |
| 未找到 codex 命令 | Codex CLI 没装 | 按官方文档装；装完 `codex login` |
| 4507 未监听 | appserver 没起 | 手动开一次 Codex；有些版本需要先登录 |
| 计划任务注册失败 | 权限不足 | 加 `-SkipTask` 跳过，改手动启动 `start-control.ps1` |

**如果 `client.py status` 报连接被拒**：
```powershell
netstat -ano | findstr :4510     # 看端口在不在听
```
不在听 → 控制服务没起 → 手工跑 `start-control.ps1` 看它报什么。

**如果服务起来了但 `/codex` 还是没反应**：
→ 飞书桥用的是**启动时加载的旧代码**，必须重启桥进程。

### 第 5 步：重启飞书桥

```powershell
schtasks /End /TN "DSH-Feishu-Bridge"
schtasks /Run /TN "DSH-Feishu-Bridge"
```
（任务名可能不同，用 `schtasks /Query /FO LIST | findstr /i feishu` 查）

或者如果桥是手工跑的，把它 Ctrl+C 再重新启动。

### 第 6 步：验证（必须做，别跳）

**在本机验证控制服务：**
```powershell
python "$env:USERPROFILE\.dsh\codex-bridge\client.py" --transport
python "$env:USERPROFILE\.dsh\codex-bridge\client.py" status
```
期望：第一条打印 `tcp://127.0.0.1:4510`；第二条返回 JSON（可能是「尚未选择会话」，那是正常的）。

**在飞书里验证（这一步最关键）：**
依次发送：
1. `/codex 状态` —— 应回复当前会话/服务状态
2. `/codex 列表` —— 应回复会话列表
3. `/codex 新建 测试任务` —— 应回复创建成功
4. `/codex 在 1 到 5 之间随机说一个数字` —— 应真的调起 Codex 并返回结果

**如果 1-3 有响应但 4 没动静** → 控制服务通了，但 Codex 执行层有问题（查 4507 和 `codex login`）。

## 硬性约束（必须遵守）

- **不要修改 `~/.dsh/feishu-bridge/.env`**，也不要读取/打印里面的密钥
- **不要修改 `bridge.py`**（路由已经写好了，改它只会引入新问题）
- **不要提交 `state.sqlite` / `aliases.json` / `appserver.token`** —— 这些是本机运行时文件，仓库 `.gitignore` 里已排除
- **不要动 `~/.dsh/feishu-bridge/` 下的其他文件**
- 控制服务**只听 127.0.0.1**，不要改成 `0.0.0.0`，不要对外暴露

## 完成后请报告

1. 每步的执行结果（成功/失败）
2. `client.py --transport` 和 `client.py status` 的原始输出
3. 飞书里 4 条测试命令的实际回复（截图或文字）
4. 如果哪步失败，贴完整报错

**不要只说"装好了"，要说"我验证了 X、Y、Z，结果是……"。**
