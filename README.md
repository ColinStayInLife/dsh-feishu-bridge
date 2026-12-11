# DSH Feishu Bridge

把飞书消息桥接进 [DeepSeek Harness](https://www.deepseek.com/en/harness/) 会话的桥接程序。

飞书 ↔ 桥 ↔ DSH Web API（`127.0.0.1:3080`）↔ 持久会话。

---

## 它做什么

- 飞书私聊/DM 的消息 → 转发给 DSH 的一个**持久会话**（每个 chat 一个 session）
- DSH 的回复 → 以**飞书静态卡片**发回
- 支持图片（自动切视觉模型）、文件发送（有白名单）、超时续等
- 首次可用握手模式自报 `open_id` / `chat_id`，方便配置白名单
- 回复卡片的标题自动提取内容概览
- 宿主审批转发到飞书；回复 `批准 编号` / `拒绝 编号`，不占用模型对话队列
- **`/superagent` 命令**：把手机飞书的指令转给本地 Superagent（3082）开工单，不占用对话会话
- Windows 隐藏启动器、自动重启和单实例保护

---

## 前置条件

| 依赖 | 版本/说明 |
|---|---|
| Python | 3.10+ |
| `lark-oapi` | 飞书官方 SDK |
| `pillow` | 图片压缩 |
| DSH | 已跑起来，Web 在 `127.0.0.1:3080` |
| 飞书应用 | 自建应用，开启**机器人**能力 + **长连接（WebSocket）** 接收消息 |

---

## 安装

### 1. 拉代码

```bash
git clone https://github.com/ColinStayInLife/dsh-feishu-bridge.git ~/.dsh/feishu-bridge
cd ~/.dsh/feishu-bridge
```

### 2. 建虚拟环境

```bash
python3 -m venv ~/.venvs/feishu-bridge
~/.venvs/feishu-bridge/bin/pip install lark-oapi pillow
```

### 3. 配凭据

```bash
cp .env.example .env
# 编辑 .env，填 FEISHU_APP_ID / FEISHU_APP_SECRET
chmod 600 .env
```

> 编辑桥目录的 `.env`，填写凭据、白名单和 workspace id。入口 `bridge_env.py` 会在导入主程序前加载配置；已有进程环境变量优先。`FEISHU_ENV_FILE` 可指定其他配置文件。

### 4. 首次握手拿 id（重要）

白名单默认为空 = **拒绝所有消息**。第一次启动用握手模式：

```bash
FEISHU_BOOTSTRAP=1 python bridge_env.py
```

然后**在飞书里给机器人发一条消息**，它会回一张卡片，里面有你的 `chat_id` 和 `open_id`。
把这两个值填进 `.env`：

```
FEISHU_ALLOWED_CHAT_IDS=oc_xxxxxxxx
FEISHU_ALLOWED_SENDER_OPEN_IDS=ou_xxxxxxxx
```

填好后**去掉 `FEISHU_BOOTSTRAP=1`** 重启，桥才真正开始转发。

### 5. 拿到 DSH workspace id

```bash
python3 -c "import json;print(json.load(open('$HOME/.dsh/storages/workspace.json')))"
```

把里面的 workspace id 填进 `.env` 的 `DSH_FEISHU_WORKSPACE_ID`。

### 6. 装成 systemd 服务

```bash
mkdir -p ~/.config/systemd/user
cp systemd/dsh-feishu-bridge.service ~/.config/systemd/user/
# 按需修改 ExecStart 里的 python 路径
systemctl --user daemon-reload
systemctl --user enable --now dsh-feishu-bridge.service
journalctl --user -u dsh-feishu-bridge -f
```

> **注意**：如果你没有开启 linger，用户服务只在登录后启动。
> `loginctl enable-linger $USER` 可让它开机自启（不需要登录）。

---

## 环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `FEISHU_APP_ID` | — | **必填**，飞书应用 App ID |
| `FEISHU_APP_SECRET` | — | **必填**，飞书应用 App Secret |
| `FEISHU_ALLOWED_CHAT_IDS` | 空 | 允许的 chat_id，逗号分隔。空=全部拒绝 |
| `FEISHU_ALLOWED_SENDER_OPEN_IDS` | 空 | 允许的发送者 open_id，逗号分隔 |
| `FEISHU_BOOTSTRAP` | `0` | `1`=握手模式，只回 id 不转发 |
| `FEISHU_BOOTSTRAP_MODE` | 空 | 新版变量名，语义同 `FEISHU_BOOTSTRAP`（`1`/`true`/`yes` 均生效） |
| `FEISHU_ENV_FILE` | 桥目录的 `.env` | 凭据文件路径 |
| `DSH_API_BASE` | `http://127.0.0.1:3080` | DSH Web API |
| `DSH_FEISHU_WORKSPACE_ID` | 空 | **必填**，DSH workspace id |
| `DSH_FEISHU_TURN_TIMEOUT` | `900` | 单次轮询窗口（秒） |
| `DSH_FEISHU_TURN_HARD_CAP` | `10800` | 总等待上限（秒，默认 3 小时） |
| `DSH_FEISHU_TABLE_MODE` | `auto` | 表格模式：`auto`/`native`/`code`/`off` |
| `DSH_FEISHU_TABLE_MAX_NATIVE` | `5` | 单卡最多原生表格数 |
| `DSH_FEISHU_FILE_ROOTS` | `$HOME/,/tmp/` | 允许发送文件的根目录白名单 |

### Windows 启动

把仓库放到 `%USERPROFILE%\.dsh\feishu-bridge`，配置 `.env`，并用系统 Python 安装 `lark-oapi pillow`。
`dsh.cmd` 需要在 `PATH` 中。可将以下两条命令分别配置为登录时运行的计划任务：

```powershell
powershell.exe -NoLogo -NoProfile -NonInteractive -WindowStyle Hidden -File "$env:USERPROFILE\.dsh\feishu-bridge\run_hidden.ps1" -Component Web
powershell.exe -NoLogo -NoProfile -NonInteractive -WindowStyle Hidden -File "$env:USERPROFILE\.dsh\feishu-bridge\run_hidden.ps1" -Component Bridge
```

启动器会防止重复实例，在退出后重启进程，并把输出写到桥目录 `logs/`。Web 组件使用中立工作目录，避免 DSH 将桥专用 `.env` 中的启动键当成自己的项目配置。

### 飞书审批

`plugins/approval-feishu.mjs` 是宿主审批应答模块，`web.patch.yml` 是它的加载配置。Windows 的 Web 启动器会自动加载。
Linux 可在原有 Web 启动命令中加入该补丁，例如：

```bash
mkdir -p "$HOME/.dsh/feishu-bridge/logs"
cd "$HOME"
DSH_FEISHU_BRIDGE_DIR="$HOME/.dsh/feishu-bridge" dsh web \
  --patch "$HOME/.dsh/feishu-bridge/web.patch.yml" \
  --host 127.0.0.1 --port 3080 --no-open \
  >> "$HOME/.dsh/feishu-bridge/logs/web.log" 2>&1
```

审批目录默认是 `~/.dsh/approvals`。桥只转发自己会话的审批到对应的白名单聊天，回复会通过独立线程池直接写入回执。
通知发送失败会重试；超时、取消或没有回复均拒绝。审批策略为 `never` 的会话不会产生审批请求。
自定义目录时，桥的 `FEISHU_APPROVAL_PIPE_DIR` 和宿主的 `DSH_APPROVAL_PIPE_DIR` 必须一致。

### Superagent 控制通道（手机 → 电脑干活）

桥内置了一条通往 [dsh-superagent](https://github.com/ColinStayInLife/dsh-superagent-windows) 的短路：
在飞书里以 `/superagent` 开头的消息**不经 DSH 会话**，直接转给本地 Superagent 服务（默认 `127.0.0.1:3082`）开工单。
所以手机上发一句话，电脑上就有独立的 agent 会话去改代码、跑测试、开 PR。

| 消息 | 行为 |
|---|---|
| `/superagent 把登录页的错别字改掉` | 创建工单，交 Superagent 执行 |
| `/superagent 状态` | 回一张卡片：服务状态 / 运行中 / 排队 / 是否接单 |
| `/superagent` 或 `/superagent help` | 回使用说明 |

**三条设计约束：**

1. **鉴权由 App Secret 派生**：`token = sha256("superagent-bridge-v1:" + FEISHU_APP_SECRET)`，
   请求头带 `x-superagent-bridge`。Superagent 侧用同一算法校验，因此**两个服务只要共用同一份飞书凭据就能互认，不需要额外配密钥**。
2. **不占用对话会话**：命令走独立的 `ThreadPoolExecutor`（2 线程），普通消息仍由原桥接处理，互不阻塞。
3. **只响应显式命令**：`/superagent` 前缀不匹配的消息一律走原路径，
   避免普通聊天被误判成工单；图片消息（`image_key` 非空）也不走这条路。

**端点**：`submit`（创建工单，可带 `root_id` 回帖到原消息）、`status`（查询）。
Superagent 侧不可用时回一张"暂不可用"卡片，不会静默失败。

> 反向通道：Superagent 的产出通过 `superagent_feishu_send.py` 用**同一份 bot 凭据**发回飞书，
> 受 `FEISHU_ALLOWED_CHAT_IDS` 白名单约束（目标 chat 不在白名单内直接报错），且必须带 `om_` 开头的源消息 id。
> 独立进程调用：`python superagent_feishu_send.py <payload.json>`。

### Codex 控制通道（`/codex` —— 与 DSH 在同一个飞书对话里）

**这是本桥最容易被漏装的一块。** 桥的 `bridge.py` 里虽然写好了 `/codex` 的路由：

```python
from codex_commands import CodexChannel, is_command as is_codex_command
```

但它背后依赖 `~/.dsh/codex-bridge/client.py`（`codex_commands.py` 第 10 行 `from client import call`）。
**如果这两个文件不存在，`bridge.py` 的 `except ImportError` 会把 codex 静默降级成空实现** ——
表现是：`/codex 任务` 发出去毫无反应，日志里也没有报错。

所以要用这个功能，必须把 `codex-bridge/` 目录也装到 `~/.dsh/codex-bridge/`。

#### 架构

```
飞书消息 ─┬─ 普通文本 ──→ DSH 会话（DeepSeek）
          └─ /codex xxx ─→ CodexChannel
                              │
                              ├─ client.py ──(Unix socket / TCP)──┐
                              │                                    │
                              └────────────────────────→ service.py （控制服务）
                                                          │
                                                          ├─ state.sqlite（绑定关系）
                                                          └─ ws://127.0.0.1:4507（Codex appserver）
```

**关键点：两条通道共用同一个飞书会话**，靠命令前缀分流。`/codex` 走 Codex，
其余走 DeepSeek，互不干扰。

#### 传输层：为什么 POSIX 和 Windows 不一样

| 平台 | 传输 | 地址 | 原因 |
|---|---|---|---|
| Linux / macOS | Unix domain socket | `$XDG_RUNTIME_DIR/dsh-codex-control.sock` | 文件权限（0600）即可控访问，不占端口，无防火墙弹窗 |
| Windows | TCP 回环 | `127.0.0.1:4510` | `AF_UNIX` 在 Windows 上支持有限，`os.getuid()` 也不存在 |

两端（`client.py` 和 `service.py`）用**完全相同的地址解析逻辑**，改一边必须同步改另一边，
否则会出现「服务在监听但客户端连不上」。

可用环境变量覆盖（两端都要设）：
`DSH_CODEX_CONTROL_SOCKET`（POSIX 路径）｜`DSH_CODEX_CONTROL_HOST` / `DSH_CODEX_CONTROL_PORT`（Windows）

#### 安装（Windows）—— 一条命令

```powershell
# 在仓库根目录
powershell -NoProfile -ExecutionPolicy Bypass -File codex-bridge\install-codex.ps1
```

脚本**幂等**（可重复跑），会自动：拷文件 → 装 `websockets` → 语法自检 →
查 Codex CLI → 查 appserver → **起服务实测 `status` 调用** → 注册登录自启计划任务。

退出码 `0` = 全就绪；`1` = 有阻塞项（末尾列出「待解决」）。

**也可以让 AI 来装** —— 把 `codex-bridge/PROMPT-codex-install.md` 全文粘给
Windows 上的 AI，它会自己执行、自己验证、自己排错。这个文件里包含：
现状检查命令、报错对照表、6 步验证清单、以及明确的「不要动什么」约束。

#### 手工安装（不想用脚本时）

```powershell
Copy-Item -Recurse codex-bridge "$env:USERPROFILE\.dsh\codex-bridge"
pip install websockets
python "$env:USERPROFILE\.dsh\codex-bridge\client.py" --transport
python "$env:USERPROFILE\.dsh\codex-bridge\client.py" status
powershell -NoProfile -ExecutionPolicy Bypass -File "$env:USERPROFILE\.dsh\codex-bridge\start-control.ps1"
```

#### 自检清单

| 症状 | 原因 | 查法 |
|---|---|---|
| `/codex 新建` 无任何回复 | `client.py` 缺失 → ImportError 降级 | `python -c "import sys;sys.path.insert(0,'...codex-bridge');from client import call"` |
| `client.py status` 报连接被拒 | 控制服务没启动 | `netstat -ano \| findstr 4510`（Win）/ `ls -l /run/user/$UID/*.sock`（Linux） |
| 服务起来了但 `/codex` 仍无响应 | 桥用旧代码（没重启） | 重启桥进程 |
| `state.sqlite` 写不进去 | 目录只读 / 被占用 | 确认 `~/.dsh/codex-bridge` 可写 |

#### 安全边界

- 控制服务**只听回环**（Unix socket 或 `127.0.0.1`），不对外暴露
- `appserver.token`、`state.sqlite`、`aliases.json` 都是**本机运行时文件**，已在 `.gitignore` 里
- 桥的 `/codex` 路由**受 `FEISHU_ALLOWED_CHAT_IDS` / `FEISHU_ALLOWED_SENDER_OPEN_IDS` 双重限制**
  —— 白名单为空时，任何人都无法通过飞书触发本机的 Codex 执行

### 离线验证

在仓库根目录运行以下命令，不需要真实飞书凭据，也不会发送飞书消息：

```bash
python tests/test_features.py
python tests/test_regressions.py
python tests/test_superagent.py
node --test tests/approval-feishu.test.mjs
```

共 50 余项断言/测试，覆盖卡片标题、审批解析、入口配置、SDK 兼容、跨进程锁、任务等待时的审批调度、通知重试、
宿主超时和取消清理，以及 superagent 命令解析、鉴权 token 派生与失败降级。

---

## 关键设计（踩过的坑，别改回去）

### 1. 超时必须是「轮询窗口」而不是「硬超时」
早期版本 900s 到点直接 `return` → **那条回复永久丢失**，表现为"思考久了有结果也不回复"。
现在 900s 只是**一次轮询**：到期发"仍在生成"提示，然后继续等，直到 `TURN_HARD_CAP` 才放弃。

### 2. 飞书卡片表格有数量上限（ErrCode 11310）
单张卡片原生表格超过 5 张会被拒。`TABLE_MODE=auto` 的策略是**先拆卡**（每段 ≤5 张表），
拆完还被拒才降级成等宽代码块。**不要直接降级** —— 拆卡能保留飞书原生表格的观感。

### 3. 最终投递必须有兜底
`update_card` 失败要 `send_card` 补发，否则用户看到的是卡在"生成中"的旧卡片。

### 4. Windows 用 `msvcrt` 而不是 `fcntl`
两个平台的锁语义不同：POSIX 记录锁按**进程**，Windows `LockFile` 按**句柄**。跨平台必须分支。

### 5. `/superagent` 必须短路，不能转发给 DSH
如果把它当普通消息转发给 DSH，模型会**用对话方式回应**（比如"好的，我来看看"）而不是真的开工单，
还会污染那个 chat 的会话上下文。所以要在消息回调里**先判断前缀再分流**，命中后直接 `return`，
连图片分支都不进。

### 6. DSH 会话游标的两种报错措辞都要认
取历史时要先要一个很大的游标再回退。**老版本** DSH 回 `past cursor <N>`，
**新版本**改成前置校验后回 `session history cut 9007199254740991 exceeds <N>`。
两种措辞都带真实游标，正则要同时匹配，否则升级 DSH 后桥会取不到历史（表现为回复缺上下文）。

---

## 跨平台

已在 Linux 与 Windows 上运行。差异点：
- 文件锁：`fcntl.flock` ↔ `msvcrt.locking`
- 进程存活判断不同
- systemd ↔ Windows 计划任务

---

## 许可

私有配置项目，未指定开源许可。
